"""Dinuu image and PDF viewer. The subprocess mode only decodes one image."""
import os
from pathlib import Path
import sys

if __name__=='__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_AS,(768*1024**2,768*1024**2))
    from PIL import Image,ImageOps
    with Image.open(sys.stdin.buffer) as src:
        if src.width*src.height>90000000:raise ValueError('Image too large')
        src.draft('RGB',(3000,3000))
        src.thumbnail((4096,4096),Image.Resampling.LANCZOS)
        picture=ImageOps.exif_transpose(src).convert('RGBA')
        sys.stdout.buffer.write(f'RGBA\n{picture.width} {picture.height}\n255\n'.encode())
        sys.stdout.buffer.write(picture.tobytes())
    sys.exit(0)

import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from gi.repository import Gtk,Gdk,GLib,Graphene

workers=ThreadPoolExecutor(2,thread_name_prefix='dinuu-reader')
MAX_REMOTE=256*1024**2

def decode(source,page,resolution):
    def run(cmd):
        source.seek(0)
        res=subprocess.run(cmd,stdin=source,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                           timeout=25,env={**os.environ,'LC_ALL':'C'})
        if res.returncode:raise ValueError('Preview unavailable. This file may be protected or damaged.')
        return res.stdout
    if page:
        n=str(page)
        data=run(['/usr/bin/pdftoppm','-singlefile','-f',n,'-l',n,'-scale-to',str(resolution),
                  '/proc/self/fd/0'])
    else:
        data=run([sys.executable,'-I',str(Path(__file__).resolve())])
    kind,dimensions,maximum,raw=data.split(b'\n',3)
    w,h=map(int,dimensions.split())
    channels=4 if kind==b'RGBA' else 3
    if kind not in (b'P6',b'RGBA') or maximum!=b'255' or not (0<w<=4096 and 0<h<=4096) or len(raw)!=channels*w*h:
        raise ValueError('Could not read this page.')
    return w,h,channels,GLib.Bytes.new(raw)

def page_count(source):
    result=subprocess.run(['/usr/bin/pdfinfo','/proc/self/fd/0'],stdin=source,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=15,env={**os.environ,'LC_ALL':'C'})
    for line in result.stdout.splitlines():
        if line.startswith(b'Pages:'):return int(line.split()[1])
    raise ValueError('Cannot open this PDF. Check whether it is password protected.')

class Canvas(Gtk.Widget):
    def __init__(self):
        super().__init__(halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER)
        self.texture=None
    def do_snapshot(self,snapshot):
        if self.texture:
            rect=Graphene.Rect()
            rect.init(0,0,self.get_width(),self.get_height())
            snapshot.append_texture(self.texture,rect)

class Viewer(Gtk.Window):
    def __init__(self,host,ui,title,pdf,*,path=None,row=None,drive=None):
        super().__init__(title='Dinuu · Preview',application=host.get_application(),
                         default_width=1000,default_height=740)
        self.host=host;self.ui=ui;self.pdf=pdf
        self.path=path;self.row=row;self.drive=drive
        self.account=host.client if row is not None else None
        self.switch_handler=None
        if self.account:
            self.switch_handler=host.switcher.connect('notify::selected',lambda *_:self.close())
        self.cancel=threading.Event()
        self.source=None;self.page=1 if pdf else 0;self.total=0
        self.factor=1.;self.resolution=0;self.loaded=None
        self.running=False;self.timer=0;self.anchor=None
        self.hide_timer=0
        self.host_close=host.connect('unrealize',lambda *_:self.close())
        base=Gtk.Overlay();self.set_child(base)
        self.top=top=ui.pad(ui.box(gap=6),6)
        top.set_valign(Gtk.Align.START);top.add_css_class('dim')
        top.append(ui.icon('application-pdf' if pdf else 'image-x-generic',22))
        name=ui.label(title,'',True);name.set_max_width_chars(42);name.set_tooltip_text(title);top.append(name)
        if pdf:
            self.prev=ui.tool('go-previous','Previous page',lambda:self.turn(-1))
            self.next=ui.tool('go-next','Next page',lambda:self.turn(1))
            self.number=Gtk.SpinButton.new_with_range(1,1,1)
            self.number.set_width_chars(4)
            self.number.connect('value-changed',lambda field:self.goto(field.get_value_as_int()))
            self.pages=ui.label('/ …','muted')
            for widget in (self.prev,self.number,self.pages,self.next):top.append(widget)
            self.prev.set_sensitive(False);self.next.set_sensitive(False)
        top.append(ui.tool('zoom-out','Zoom out',lambda:self.zoom(-1)))
        self.level=Gtk.Button(label='100%');self.level.add_css_class('flat')
        self.level.connect('clicked',lambda *_:self.zoom(0));top.append(self.level)
        top.append(ui.tool('zoom-in','Zoom in',lambda:self.zoom(1)))
        top.append(ui.tool('zoom-fit-best','Fit to window   Ctrl+0',lambda:self.zoom(0)))
        self.full_button=ui.tool('view-fullscreen','Fullscreen   F / F11',self.full)
        top.append(self.full_button)
        top.append(ui.tool('window-close','Close   Esc',self.close))
        self.canvas=Canvas()
        self.sc=Gtk.ScrolledWindow(vexpand=True,hexpand=True)
        self.sc.set_child(self.canvas);base.set_child(self.sc)
        base.add_overlay(top)
        self.ax=self.sc.get_hadjustment();self.ay=self.sc.get_vadjustment()
        self.centers={}
        for adj in (self.ax,self.ay):
            adj.connect('notify::page-size',self.layout)
            adj.connect('notify::upper',self.recenter)
        wheel=Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.delta=0
        def scroll(ctrl,dx,dy):
            if not ctrl.get_current_event_state()&Gdk.ModifierType.CONTROL_MASK:return False
            self.delta+=dy
            if abs(self.delta)>=.65:
                self.zoom(1 if self.delta<0 else -1);self.delta=0
            return True
        wheel.connect('scroll',scroll);self.sc.add_controller(wheel)
        # The canvas moves during a pan. Use stationary viewport coordinates
        # so each motion has the same origin, including on high-DPI displays.
        drag=Gtk.GestureDrag(button=1)
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect('drag-begin',self.begin_drag);drag.connect('drag-update',self.pan)
        drag.connect('drag-end',self.end_drag)
        drag.connect('cancel',self.end_drag)
        self.sc.add_controller(drag)
        tap=Gtk.GestureClick(button=1)
        tap.connect('released',lambda _,n,x,y:self.full() if n==2 else None)
        self.sc.add_controller(tap)
        self.footer=footer=ui.pad(ui.box(gap=6),7)
        footer.set_valign(Gtk.Align.END);footer.add_css_class('dim')
        base.add_overlay(footer)
        self.status=ui.label('Loading preview…','muted',True);footer.append(self.status)
        if row is not None:
            footer.append(ui.tool('document-properties','Properties',lambda:host.properties(row,self)))
            self.download_button=ui.button('Download…' if pdf else 'Download',self.download,'folder-download','primary')
            footer.append(self.download_button)
        else:footer.append(ui.button('Open externally',lambda:(self.close(),host.external(path)),'document-open','flat'))
        keys=Gtk.EventControllerKey();keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed',self.key);self.add_controller(keys)
        motion=Gtk.EventControllerMotion()
        motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        motion.connect('motion',self.reveal_controls);base.add_controller(motion)
        self.connect('notify::fullscreened',self.full_layout)
        self.full_layout()
        self.connect('unrealize',self.dispose_preview)
        self.present()
        if row is not None:
            key=(host.client,row['id'],row.get('thumbnailVersion'),row.get('modifiedTime'))
            thumb=host.cache.get(key)
            if thumb:
                self.canvas.texture=thumb;self.layout()
        ui.async_task(self.fetch,self.fetched,workers)

    def fetch(self):
        if self.path is not None:
            if not self.path.is_file():raise ValueError('File unavailable.')
            source=self.path.open('rb')
        else:
            if not self.row.get('capabilities',{}).get('canDownload',True):
                raise ValueError('The owner has restricted access to this file.')
            size=int(self.row.get('size',0))
            if size>MAX_REMOTE:raise ValueError('Preview limit is 256 MiB. Choose Download to save this file.')
            # Anonymous, seekable and automatically reclaimed even on a crash.
            source=tempfile.TemporaryFile(mode='w+b',dir='/tmp')
            def receive(response):
                progress=0
                for data in response.iter_content(256*1024):
                    if self.cancel.is_set():raise ValueError('Preview closed')
                    if source.tell()+len(data)>MAX_REMOTE:raise ValueError('Preview exceeds 256 MiB.')
                    source.write(data)
                    if size and source.tell()-progress>=1024**2:
                        progress=source.tell()
                        GLib.idle_add(self.progress,min(100,progress*100//size))
                if size and size!=source.tell():raise ValueError('Incomplete preview. Reopen to retry.')
                source.seek(0)
            Drive,base,file_id=self.drive
            api=Drive(self.account.account)
            api.token,api.until=self.account.token,self.account.until
            try:
                api.call('GET',base+'files/'+file_id(self.row),
                         params={'alt':'media','supportsAllDrives':'true'},stream=True,relay=receive)
            except Exception:
                source.close();raise
            finally:api.session.close()
        try:
            if self.cancel.is_set():raise ValueError('Preview closed')
            return source,page_count(source) if self.pdf else 0
        except Exception:
            source.close();raise

    def progress(self,n):
        if not self.cancel.is_set():self.status.set_text(f'Loading preview · {n}%')
        return False

    def fetched(self,result,error):
        if self.cancel.is_set():
            if result:result[0].close()
            return
        if error:self.status.set_text(error);return
        self.source,self.total=result
        if self.pdf:
            self.number.set_range(1,self.total)
            self.pages.set_text(f'/ {self.total}')
            self.next.set_sensitive(self.total>1)
        self.request_page()

    def quality(self):
        return 0 if not self.pdf else (1500 if self.factor<=1 else 2400 if self.factor<=2 else 3600)

    def request_page(self):
        self.timer=0
        if self.cancel.is_set() or self.running or not self.source:return False
        page,res=self.page,self.quality()
        if self.loaded==page and self.resolution>=res:return False
        self.running=True;source=self.source
        self.status.set_text('Rendering page…' if page else 'Opening image…')
        def done(value,error):
            self.running=False
            if self.cancel.is_set():
                source.close();return
            if page!=self.page:
                if not self.timer:self.request_page()
                return
            if error:self.status.set_text(error);return
            w,h,c,pixels=value
            fmt=Gdk.MemoryFormat.R8G8B8A8 if c==4 else Gdk.MemoryFormat.R8G8B8
            self.canvas.texture=Gdk.MemoryTexture.new(w,h,fmt,pixels,w*c)
            self.resolution=res;self.loaded=page
            if not self.pdf:
                self.source.close();self.source=None
            self.status.set_text('Ctrl + scroll to zoom   ·   Drag to pan'+('   ·   ← → to change page' if page else ''))
            self.layout();self.canvas.queue_draw()
            if self.quality()>res and not self.timer:self.request_page()
        self.ui.async_task(lambda:decode(source,page,res),done,workers)
        return False

    def goto(self,page):
        if not self.pdf or not 1<=page<=self.total or page==self.page:return
        self.page=page;self.number.set_value(page)
        self.prev.set_sensitive(page>1);self.next.set_sensitive(page<self.total)
        self.canvas.texture=None;self.canvas.queue_draw();self.loaded=None
        self.centers.clear();self.ay.set_value(0);self.status.set_text('Rendering page…')
        if self.timer:GLib.source_remove(self.timer)
        self.timer=GLib.timeout_add(60,self.request_page)

    def turn(self,delta):self.goto(self.page+delta)

    def layout(self,*_):
        tex=self.canvas.texture
        if not tex:return
        w,h=tex.get_width(),tex.get_height()
        gap=0 if self.is_fullscreen() else 12
        fit=min(max(1,self.sc.get_width()-gap)/w,max(1,self.sc.get_height()-gap)/h)
        self.canvas.set_size_request(max(1,round(w*fit*self.factor)),max(1,round(h*fit*self.factor)))

    def recenter(self,adj,*_):
        center=self.centers.pop(adj,None)
        if center is not None:adj.set_value(center*adj.get_upper()-adj.get_page_size()/2)

    def zoom(self,step):
        before=self.factor
        self.factor=max(.25,min(8.,self.factor*1.25**step)) if step else 1.
        if before==self.factor:return
        self.end_drag()
        for adj in (self.ax,self.ay):
            self.centers[adj]=(adj.get_value()+adj.get_page_size()/2)/max(1,adj.get_upper())
        self.level.set_label(f'{round(self.factor*100)}%')
        self.layout()
        if self.pdf and self.source and self.quality()>self.resolution:
            if self.timer:GLib.source_remove(self.timer)
            self.timer=GLib.timeout_add(160,self.request_page)

    def begin_drag(self,gesture,x,y):
        if gesture:
            target=self.sc.pick(x,y,Gtk.PickFlags.DEFAULT)
            if target and target.get_ancestor(Gtk.Scrollbar):
                gesture.set_state(Gtk.EventSequenceState.DENIED);return
        self.centers.clear()
        self.dragging=False
        self.anchor=(self.ax.get_value(),self.ay.get_value())
    def end_drag(self,*_):
        self.anchor=None;self.dragging=False
        self.sc.set_cursor_from_name('grab' if self.factor>1 else 'default')

    def pan(self,gesture,dx,dy):
        if self.anchor:
            if gesture and not self.dragging:
                if abs(dx)+abs(dy)<4:return
                self.dragging=True
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.sc.set_cursor_from_name('grabbing')
            self.ax.set_value(self.anchor[0]-dx);self.ay.set_value(self.anchor[1]-dy)
    def reveal_controls(self,*_):
        if self.cancel.is_set():return
        if self.hide_timer:GLib.source_remove(self.hide_timer);self.hide_timer=0
        self.top.set_visible(True);self.footer.set_visible(True)
        def hide():
            self.hide_timer=0
            if self.is_fullscreen():
                for bar in (self.top,self.footer):
                    if bar.get_state_flags()&Gtk.StateFlags.PRELIGHT:return False
                self.top.set_visible(False);self.footer.set_visible(False)
            return False
        if self.is_fullscreen():self.hide_timer=GLib.timeout_add(1800,hide)

    def full_layout(self,*_):
        active=self.is_fullscreen()
        self.end_drag()
        self.sc.set_margin_top(0 if active else 56)
        self.sc.set_margin_bottom(0 if active else 56)
        self.full_button.get_child().get_first_child().set_from_icon_name(
            'view-restore-symbolic' if active else 'view-fullscreen-symbolic')
        self.full_button.set_tooltip_text('Exit fullscreen   Esc' if active else 'Fullscreen   F / F11')
        self.reveal_controls()

    def full(self):
        if self.is_fullscreen():self.unfullscreen()
        else:self.fullscreen()
    def key(self,_,key,code,mods):
        k=Gdk.keyval_to_lower(key)
        if k==Gdk.KEY_Escape:
            if self.is_fullscreen():self.unfullscreen()
            else:self.close()
        elif k in (Gdk.KEY_f,Gdk.KEY_F11):self.full()
        elif k in (Gdk.KEY_plus,Gdk.KEY_equal,Gdk.KEY_KP_Add):self.zoom(1)
        elif k in (Gdk.KEY_minus,Gdk.KEY_KP_Subtract):self.zoom(-1)
        elif k in (Gdk.KEY_0,Gdk.KEY_KP_0) and mods&Gdk.ModifierType.CONTROL_MASK:self.zoom(0)
        elif k in (Gdk.KEY_Page_Down,Gdk.KEY_Right):self.turn(1)
        elif k in (Gdk.KEY_Page_Up,Gdk.KEY_Left):self.turn(-1)
        else:return False
        return True
    def download(self):
        if self.pdf:
            self.close()
            self.host.download_dialog([self.row])
            return
        if self.account is not self.host.client:return
        self.download_button.set_sensitive(False)
        self.status.set_text('Downloading…')
        def finished(ok):
            if self.cancel.is_set():return
            self.download_button.set_sensitive(True)
            self.status.set_text('Saved to Downloads' if ok else 'Could not download · Check Drive status')
        self.host.quick_download([self.row],finished)
    def dispose_preview(self,*_):
        self.cancel.set()
        if self.switch_handler:self.host.switcher.disconnect(self.switch_handler);self.switch_handler=None
        if self.host_close:self.host.disconnect(self.host_close);self.host_close=0
        if self.hide_timer:GLib.source_remove(self.hide_timer);self.hide_timer=0
        if self.timer:GLib.source_remove(self.timer);self.timer=0
        self.canvas.texture=None
        if self.source and not self.running:self.source.close()
        self.source=None
