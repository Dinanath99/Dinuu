"""On-demand Google Drive client for Dinuu. Ubuntu manages the login."""
import json
import sys
import gi
gi.require_version('Gtk','4.0')
gi.require_version('Gdk','4.0')
import mimetypes
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event, local
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import time
from urllib.parse import quote, urlsplit
from uuid import uuid4

import requests
from gi.repository import Gtk, Gdk, Gio, GLib, Pango, GdkPixbuf

GOA='org.gnome.OnlineAccounts'
BASE='https://www.googleapis.com/drive/v3/'
UPLOAD='https://www.googleapis.com/upload/drive/v3/files'
FOLDER='application/vnd.google-apps.folder'
NATIVE='application/vnd.google-apps.'
EXPORT={'document':('.docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
        'spreadsheet':('.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
        'presentation':('.pptx','application/vnd.openxmlformats-officedocument.presentationml.presentation'),
        'drawing':('.pdf','application/pdf')}
VIEWS=['My Drive','Shared with me','Starred','Recent','Trash']
CHUNK=4*1024*1024

def goa(path,interface,method):
    result=Gio.bus_get_sync(Gio.BusType.SESSION,None).call_sync(
        GOA,path,interface,method,None,None,Gio.DBusCallFlags.NONE,30000,None)
    return result.unpack()

def accounts():
    objects,=goa('/org/gnome/OnlineAccounts','org.freedesktop.DBus.ObjectManager','GetManagedObjects')
    result={}
    for path,interfaces in objects.items():
        info=interfaces.get(GOA+'.Account',{})
        if info.get('ProviderType')=='google' and GOA+'.Files' in interfaces and not info.get('FilesDisabled'):
            result[path]=info.get('PresentationIdentity') or 'Google Drive'
    return result

def folder(row):
    return row['mimeType']==FOLDER

def safe_name(name):
    if not name.strip() or name in ('.','..') or '/' in name or '\x00' in name:
        raise ValueError('Use a valid file name without slashes.')
    return name

def file_id(row):
    return quote(row['id'],safe='')

# Drive supplies short-lived image URLs. Never pass the account token to the
# image service, follow redirects, or save these links or previews to disk.
def thumbnail_pixels(local,url):
    parsed=urlsplit(url)
    if parsed.scheme!='https' or parsed.netloc not in {
            'lh3.googleusercontent.com','lh4.googleusercontent.com',
            'lh5.googleusercontent.com','lh6.googleusercontent.com'}:
        return None
    if not hasattr(local,'session'):
        local.session=requests.Session()
        local.session.trust_env=False
    with local.session.get(url,stream=True,timeout=(4,7),allow_redirects=False) as response:
        if response.status_code!=200 or response.headers.get('Content-Type','').split(';')[0] not in (
                'image/jpeg','image/png','image/webp'):return None
        data=bytearray()
        for block in response.iter_content(32768):
            if len(data)+len(block)>1536*1024:return None
            data.extend(block)
    stream=Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(bytes(data)))
    return GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream,224,224,True,None)

class Drive:
    def __init__(self,account):
        self.account=account
        self.session=requests.Session()
        self.session.trust_env=False
        self.token=None
        self.until=0

    def call(self,method,url,**kw):
        # Never forward the account credential to redirects or third-party hosts.
        parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.netloc!='www.googleapis.com':
            raise ValueError('Unexpected Drive endpoint.')
        timeout=kw.pop('video_timeout',(12,90))
        relay=kw.pop('relay',None)
        sink=kw.pop('sink',None)
        preview=kw.pop('preview_limit',None)
        if sink or preview:kw['stream']=True
        for attempt in range(2):
            if time.monotonic()>=self.until:
                if self.account not in accounts():raise ValueError('Reconnect Google in Online Accounts and enable Files.')
                self.token,ttl=goa(self.account,GOA+'.OAuth2Based','GetAccessToken')
                self.until=time.monotonic()+max(0,ttl-90)
            headers={**kw.get('headers',{}),'Authorization':'Bearer '+self.token}
            try:
                with self.session.request(method,url,headers=headers,allow_redirects=False,
                        timeout=timeout,**{k:v for k,v in kw.items() if k!='headers'}) as r:
                    if r.status_code==401 and not attempt:
                        self.until=0
                        continue
                    if r.status_code==308 and method=='PUT':return {'range':r.headers.get('Range','')}
                    if r.status_code==401:raise ValueError('Sign in again in Ubuntu Online Accounts.')
                    if r.status_code==403:raise ValueError('Drive denied this action. Check Files access, permissions and quota.')
                    if r.status_code==404:raise ValueError('Item unavailable. Refresh this folder.')
                    if not 200<=r.status_code<300:raise ValueError(f'Drive error {r.status_code}. Refresh and try again.')
                    if relay:return relay(r)
                    if preview:
                        data=bytearray()
                        for block in r.iter_content(65536):
                            if len(data)+len(block)>preview:return None
                            data.extend(block)
                        return bytes(data)
                    if sink:
                        tmp,report,name=sink
                        for chunk in r.iter_content(1024*1024):
                            tmp.write(chunk)
                            report(f'{name} · {GLib.format_size(tmp.tell())}')
                        return
                    if url==UPLOAD:return r.headers['Location']
                    return r.json() if r.content else {}
            except requests.RequestException:
                raise ValueError('Google Drive connection interrupted. Check your network and refresh.') from None

    def listing(self,view,parent,query=None):
        clauses=['trashed = true' if view=='Trash' else 'trashed = false']
        if query:
            escaped=query.replace('\\','\\\\').replace("'","\\'")
            clauses.append(f"name contains '{escaped}'")
        if parent:
            if not all(c.isalnum() or c in '_-' for c in parent):raise ValueError('Invalid folder.')
            clauses.append(f"'{parent}' in parents")
        elif view=='Shared with me':clauses.append('sharedWithMe')
        elif view=='Starred':clauses.append('starred = true')
        elif view=='Recent':clauses.append('viewedByMeTime > \'1970-01-01T00:00:00Z\'')
        params={'q':' and '.join(clauses),'spaces':'drive','pageSize':200,
                'orderBy':'viewedByMeTime desc' if view=='Recent' else 'folder,name_natural',
                'fields':'nextPageToken,files(id,name,mimeType,size,starred,modifiedTime,thumbnailLink,thumbnailVersion,capabilities(canTrash,canDownload,canRename,canAddChildren))'}
        while True:
            page=self.call('GET',BASE+'files',params=params)
            yield from page.get('files',[])
            if not page.get('nextPageToken') or view=='Recent':break
            params['pageToken']=page['nextPageToken']

    def quota(self):
        return self.call('GET',BASE+'about',params={'fields':'storageQuota(usage,limit)'}).get('storageQuota',{})

    def update(self,row,changes):
        return self.call('PATCH',BASE+'files/'+file_id(row),json=changes,params={'supportsAllDrives':'true'})

    def mkdir(self,parent,name):
        return self.call('POST',BASE+'files',json={'name':safe_name(name),'parents':[parent],'mimeType':FOLDER},
                         params={'supportsAllDrives':'true'})['id']

    def upload(self,path,parent,report,verify):
        verify(path)
        if path.is_dir():
            report(path.name)
            child=self.mkdir(parent,path.name)
            for item in path.iterdir():self.upload(item,child,report,verify)
            return
        if not path.is_file():raise ValueError('Only regular files can be uploaded.')
        with path.open('rb') as src:
            total=os.fstat(src.fileno()).st_size
            mime=mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
            chunks=iter(lambda:src.read(CHUNK),b'') if total else [b'']
            self.stream_upload(path.name,parent,mime,total,chunks,report)

    def stream_upload(self,name,parent,mime,total,chunks,report):
        url=self.call('POST',UPLOAD,params={'uploadType':'resumable','supportsAllDrives':'true'},
            json={'name':name,'parents':[parent]},
            headers={'X-Upload-Content-Type':mime,'X-Upload-Content-Length':str(total)})
        start=0
        for chunk in chunks:
            report(f'{name} · {GLib.format_size(start)} / {GLib.format_size(total)}')
            end=start+len(chunk)
            if end>total or (end<total and (not chunk or len(chunk)%262144)):
                raise ValueError('File size changed during copy.')
            headers={'Content-Type':mime}
            if total:headers['Content-Range']=f'bytes {start}-{end-1}/{total}'
            result=self.call('PUT',url,data=chunk,headers=headers)
            if 'id' in result and end==total:return
            if result.get('range')!=f'bytes=0-{end-1}' or end>=total:break
            start=end
        raise ValueError('Incomplete upload. Refresh Drive.')

    def copy_to(self,target,rows,parent,report):
        if self.account==target.account:raise ValueError('Choose another account.')
        # Snapshot metadata before creating anything, including for shared folders.
        plan=[]
        def collect(items,owner):
            for row in items:
                if len(plan)>=10000:raise ValueError('Copy fewer than 10,000 items at once.')
                report('Checking · '+row['name'])
                idx=len(plan)
                plan.append((row,owner))
                if folder(row):
                    collect(self.listing('My Drive',row['id']),idx)
                elif not row.get('capabilities',{}).get('canDownload',True):
                    raise ValueError('Download restricted: '+row['name'])
                elif row['mimeType'].startswith(NATIVE) and row['mimeType'][len(NATIVE):] not in EXPORT:
                    raise ValueError('Unsupported Google item: '+row['name'])
        collect(rows,None)
        folders={None:parent}
        for idx,(row,owner) in enumerate(plan):
            name=row['name'];dest=folders[owner]
            report('Copying · '+name)
            if folder(row):
                folders[idx]=target.mkdir(dest,name)
                continue
            mime=row['mimeType']
            url=BASE+'files/'+file_id(row)
            params={'alt':'media','supportsAllDrives':'true'}
            native=mime.startswith(NATIVE)
            if native:
                suffix,mime=EXPORT[mime[len(NATIVE):]]
                name+=suffix;url+='/export';params={'mimeType':mime}
            def relay(response):
                # Keep just one upload block in memory. Google exports lack a known length.
                def blocks():
                    buf=bytearray()
                    for part in response.iter_content(256*1024):
                        buf.extend(part)
                        if len(buf)>=CHUNK:
                            yield bytes(buf[:CHUNK])
                            del buf[:CHUNK]
                    if buf or not total:yield bytes(buf)
                if native:
                    data=bytearray()
                    for piece in response.iter_content(256*1024):
                        data.extend(piece)
                        if len(data)>16*1024**2:raise ValueError('Google export too large.')
                    total=len(data)
                    chunks=(bytes(data[i:i+CHUNK]) for i in range(0,max(1,total),CHUNK))
                else:
                    total=int(row.get('size',response.headers.get('Content-Length',-1)))
                    if total<0:raise ValueError('Unknown file size. Refresh Drive.')
                    chunks=blocks()
                target.stream_upload(name,dest,mime,total,chunks,report)
            self.call('GET',url,params=params,stream=True,relay=relay,headers={'Accept-Encoding':'identity'})
        return len(plan)

    def download(self,row,directory,report):
        name=safe_name(row['name'])
        report(name)
        if folder(row):
            target=directory/name
            target.mkdir()
            for child in self.listing('My Drive',row['id']):self.download(child,target,report)
            return
        url=BASE+'files/'+file_id(row)
        params={'alt':'media','supportsAllDrives':'true'}
        if row['mimeType'].startswith(NATIVE):
            fmt=EXPORT.get(row['mimeType'][len(NATIVE):])
            if not fmt:raise ValueError('Open this Google item in the browser instead.')
            name+=fmt[0];url+='/export';params={'mimeType':fmt[1]}
        target=directory/name
        if os.path.lexists(target):raise ValueError('Already exists: '+name)
        with tempfile.NamedTemporaryFile(dir=directory,prefix='.dinuu-download-',delete=False) as tmp:
            partial=Path(tmp.name)
            try:
                self.call('GET',url,params=params,sink=(tmp,report,name))
                tmp.close()
                # Publish only complete files. Never replace an existing name.
                Gio.File.new_for_path(str(partial)).move(Gio.File.new_for_path(str(target)),
                    Gio.FileCopyFlags.NOFOLLOW_SYMLINKS|Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE,None,None)
            finally:partial.unlink(missing_ok=True)

class VideoBuffer:
    """Aligned read-ahead shared by all the player's HTTP range requests."""
    block=64*1024
    limit=512  # 32 MiB per player
    span=128   # stream the first 64 KiB without waiting for the rest of an 8 MiB range

    def __init__(self,client,endpoint,size,stopped):
        from threading import Condition
        self.client=client
        self.endpoint=endpoint
        self.size=size
        self.count=(size+self.block-1)//self.block
        self.stopped=stopped
        self.cursor=0
        self.data=OrderedDict()
        self.pending={}
        self.lock=Condition()
        self.local=local()
        self.workers=ThreadPoolExecutor(3,thread_name_prefix='drive-range')

    def request(self,index,span):
        # Called under the condition lock. A seek shares any overlapping fetch.
        if index>=self.count or index in self.data or index in self.pending:return
        end=index+1
        while end<min(index+span,self.count) and end not in self.data and end not in self.pending:
            end+=1
        job=self.workers.submit(self.fetch,index,end)
        for i in range(index,end):self.pending[i]=job
        def complete(f):
            with self.lock:
                for i in range(index,end):self.pending.pop(i,None)
                self.lock.notify_all()
        job.add_done_callback(complete)

    def fetch(self,first,end):
        if self.stopped.is_set():return
        if not hasattr(self.local,'api'):
            api=self.local.api=Drive(self.client.account)
            api.token,api.until=self.client.token,self.client.until
        api=self.local.api
        lo=first*self.block;hi=min(self.size,end*self.block)-1
        def receive(response):
            if response.status_code==206:
                if response.headers.get('Content-Range')!=f'bytes {lo}-{hi}/{self.size}':
                    raise ValueError('Video changed. Refresh Drive and try again.')
            elif lo or hi!=self.size-1:raise ValueError('Drive did not return the requested range.')
            for i,chunk in enumerate(response.iter_content(self.block),first):
                if self.stopped.is_set():return
                if i>=end or len(chunk)!=min(self.block,self.size-i*self.block):
                    raise ValueError('Incomplete video range. Retry playback.')
                with self.lock:
                    if self.stopped.is_set():return
                    self.data[i]=chunk
                    while len(self.data)>self.limit:self.data.popitem(last=False)
                    # Stop reading a stale range when playback jumps away.
                    if end-first>8 and (self.cursor>=end or self.cursor+32<first):
                        self.lock.notify_all()
                        return
                    self.lock.notify_all()
        api.call('GET',self.endpoint,params={'alt':'media','supportsAllDrives':'true'},
                 headers={'Range':f'bytes={lo}-{hi}','Accept-Encoding':'identity'},
                 stream=True,relay=receive,video_timeout=(6,15))

    def read(self,start,end):
        index=start//self.block
        with self.lock:
            if self.stopped.is_set():return b''
            self.cursor=index
            for attempt in range(2):
                if index in self.data:break
                self.request(index,self.span)
                job=self.pending.get(index)
                while index not in self.data and index in self.pending:
                    self.lock.wait()
                    if self.stopped.is_set():return b''
                if index not in self.data:
                    if job:job.result()
                    if self.cursor!=index:return b''
            if index not in self.data:raise ValueError('Video range unavailable. Retry playback.')
            self.data.move_to_end(index)
            chunk=self.data[index]
            # Keep a window ahead of the playhead. Reserve a worker for seeks.
            if end-start>self.block and len(set(self.pending.values()))<2:
                for next_id in range(index+1,min(self.count,index+17)):
                    if next_id not in self.data and next_id not in self.pending:
                        self.request(next_id,self.span)
                        break
            offset=start%self.block
            return chunk[offset:offset+end-start+1]

    def close(self):
        with self.lock:
            self.data.clear()
            self.lock.notify_all()
        self.workers.shutdown(wait=False,cancel_futures=True)

class VideoStream:
    """One short-lived loopback URL for GTK. Only Drive talks to Google with OAuth."""
    def __init__(self,client,row):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import re
        from threading import Thread
        self.stopped=Event()
        self.error=''
        size=int(row.get('size') or 0)
        if size<=0:raise ValueError('No playable video data is available.')
        path='/'+uuid4().hex
        endpoint=BASE+'files/'+file_id(row)
        mime=row['mimeType']
        if not re.fullmatch(r'video/[a-zA-Z0-9.+_-]+',mime):mime='application/octet-stream'
        stream=self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def setup(self):
                super().setup()
                self.connection.settimeout(12)

            def do_HEAD(self):self.serve(False)
            def do_GET(self):self.serve(True)

            def serve(self,body):
                if (self.path!=path or stream.stopped.is_set() or self.headers.get('Origin')
                        or self.headers.get('Host')!=self.server.expected_host):
                    self.send_error(404);return
                hdr=self.headers.get('Range')
                start,end=0,size-1
                if hdr:
                    match=re.fullmatch(r'bytes=(\d*)-(\d*)',hdr)
                    if not match or not any(match.groups()):
                        self.send_error(416);return
                    a,b=match.groups()
                    if a:
                        start=int(a)
                        if b:end=min(int(b),end)
                    else:start=max(0,size-int(b))
                    if start>end:
                        self.send_response(416);self.send_header('Content-Range',f'bytes */{size}')
                        self.end_headers();return
                def headers():
                    self.send_response(206 if hdr else 200)
                    self.send_header('Accept-Ranges','bytes')
                    self.send_header('Content-Type',mime)
                    self.send_header('Cache-Control','no-store')
                    self.send_header('Content-Length',str(end-start+1))
                    if hdr:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                    self.end_headers()
                if not body:headers();return
                sent=False
                try:
                    pos=start
                    while pos<=end and not stream.stopped.is_set():
                        chunk=stream.buffer.read(pos,end)
                        if not chunk:return
                        if not sent:headers();sent=True
                        self.wfile.write(chunk)
                        pos+=len(chunk)
                except (ValueError,GLib.Error) as exc:
                    if stream.stopped.is_set():return
                    stream.error=str(exc) if isinstance(exc,ValueError) else 'Check Google sign-in and retry.'
                    if not sent:self.send_error(502)
                except OSError:
                    # GStreamer cancels the old request when seeking or closing.
                    pass


        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.buffer=VideoBuffer(client,endpoint,size,self.stopped)
        # MP4 indexes can be at either end. Fetch the small tail alongside startup.
        with self.buffer.lock:
            self.buffer.request(0,self.buffer.span)
            if mime in ('video/mp4','video/quicktime') and size>4*1024*1024:
                self.buffer.request(self.buffer.count-8,8)
        self.server.expected_host='127.0.0.1:'+str(self.server.server_port)
        self.url='http://'+self.server.expected_host+path
        self.worker=Thread(target=self.server.serve_forever,args=(.05,),daemon=True)
        self.worker.start()

    def close(self):
        if self.stopped.is_set():return
        self.stopped.set()
        self.buffer.close()
        self.server.shutdown()
        self.server.server_close()

class PlayerProcess:
    """Keep native media decoding and teardown outside the file manager."""
    def __init__(self,owner,row,muted):
        self.owner=owner
        self.file_id=row['id']
        self.row=row
        self.client=owner.client
        self.closing=False
        self.ready=False
        # Keep names, IDs, and account information out of the command line.
        # The helper gets its own OAuth token through Ubuntu Online Accounts.
        payload={'account':owner.client.account,'view':owner.title_line.get_text(),
                 'muted':muted,'row':{key:row[key] for key in ('id','mimeType','size','name') if key in row}}
        data=json.dumps(payload).encode()+b'\n'
        self.proc=subprocess.Popen([sys.executable,'-I','-X','faulthandler',str(Path(__file__).resolve()),'--player'],
                                   stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0)
        self.watch=GLib.timeout_add(200,self.poll)
        self.reader=GLib.io_add_watch(self.proc.stdout,GLib.PRIORITY_DEFAULT,
                    GLib.IO_IN|GLib.IO_HUP|GLib.IO_ERR,self.message)
        try:
            while data:
                count=self.proc.stdin.write(data)
                if not count:raise BrokenPipeError()
                data=data[count:]
        except OSError:
            self.close()
            raise

    def message(self,pipe,condition):
        if condition&GLib.IO_IN:
            msg=os.read(pipe.fileno(),128)
            if b'R' in msg:self.ready=True
            # The player can request only the item it was opened with.
            if (b'D' in msg and not self.closing and self.owner.player is self
                    and self.owner.client is self.client):
                self.owner.quick_download([self.row],self.download_result)
            if msg:return True
        self.reader=0
        return False

    def download_result(self,ok):
        if not self.closing and self.proc.poll() is None:
            try:self.proc.stdin.write(b'S' if ok else b'E')
            except OSError:pass

    def present(self):
        if not self.closing and self.proc.poll() is None:
            try:self.proc.stdin.write(b'P')
            except OSError:return False
            return True
        return False

    def close(self):
        if self.closing:return
        self.closing=True
        self.proc.stdin.close()  # EOF also closes the player if Dinuu exits.
        self.deadline=time.monotonic()+4

    def poll(self):
        code=self.proc.poll()
        if code is None:
            if self.closing and time.monotonic()>self.deadline:
                self.proc.terminate()
                self.deadline=time.monotonic()+5
            return True
        if self.reader:GLib.source_remove(self.reader);self.reader=0
        self.proc.stdout.close()
        self.proc.stdin.close()
        if self.owner.player is self:
            self.owner.player=None
            if not self.owner.closed and code and not self.closing:
                self.owner.say('Video player stopped. Select Play to try again.')
        if code:
            print(f'Dinuu video player exit {code}, closing={self.closing}',file=sys.stderr,flush=True)
        return False

def media_item(row):
    mime=row['mimeType']
    return mime.startswith(('image/','video/')) or (
        mime=='application/octet-stream' and Path(row['name']).suffix.lower() in
        ('.jpg','.jpeg','.png','.webp','.gif','.bmp','.tif','.tiff','.mp4','.webm','.mov','.mkv'))

def readable(row):
    mt=row['mimeType']
    return mt=='application/pdf' or mt.startswith('image/') or (mt=='application/octet-stream' and
        Path(row['name']).suffix.lower() in ('.pdf','.jpg','.jpeg','.png','.webp','.gif','.bmp','.tif','.tiff'))

class DriveWindow(Gtk.ApplicationWindow):
    def __init__(self,host,app):
        super().__init__(application=host.get_application(),title='Google Drive · Dinuu',
                         default_width=1160,default_height=760,icon_name='folder-remote')
        self.player=None
        self.host=host
        self.app=app
        # Drive is loaded lazily. A running 1.16 host may outlive the update
        # and still expose the original Pane.setup instead of Pane.make_tile.
        self.make_tile=getattr(app.Pane,'make_tile',None)
        if self.make_tile is None:
            from types import SimpleNamespace
            legacy=SimpleNamespace(pixels=self.pixels,file_tooltip=self.tooltip,
                                   update_mark=app.Pane.update_mark)
            self.make_tile=lambda item,grid,px,tip:app.Pane.setup(legacy,None,item,grid)
        self.client=None
        self.busy=self.writing=self.closed=self.cancelled=False
        self.resume=Event();self.resume.set()
        self.grid=host.settings.get('drive_grid',True)
        self.levels={g:max(0,min(7,host.settings.get('drive_'+key,host.settings.get(key,2))))
                     for g,key in [(True,'grid_size'),(False,'list_size')]}
        self.filter_timer=0
        self.thumb_pool=ThreadPoolExecutor(4,thread_name_prefix='drive-preview')
        self.thumb_local=local()
        self.cache=OrderedDict();self.inflight=set();self.retry={};self.thumb_timer=0
        self.bound=set();self.zoom_tick=0;self.delta=0;self.list=None;self.pending_click=None
        self.parents=[];self.forward_stack=[];self.restore_id=None;self.resetting=False
        self.trail=[]
        self.view=VIEWS[0]
        self.pending_upload=None
        self.rows=[];self.filtered=[]
        self.drag_key='dinuu-drive-'+uuid4().hex
        self.drag_rows=[]
        self.buttons={}
        # Keep the navigation buttons fixed as paths and search text change.
        header=Gtk.HeaderBar()
        self.set_titlebar(header)
        header.pack_start(app.icon('folder-remote',21))
        self.brand=app.label('Google Drive','accent')
        header.pack_start(self.brand)
        self.back_btn=app.tool('go-previous','Back   Alt+Left',self.back)
        self.next_btn=app.tool('go-next','Forward   Alt+Right',self.forward)
        for btn in (self.back_btn,self.next_btn,app.tool('view-refresh','Refresh   F5',self.refresh)):
            header.pack_start(btn)
        self.location=Gtk.Stack(hexpand=True)
        self.location.add_css_class('pathbar')
        self.title_line=app.label('My Drive','',True)
        self.title_line.set_margin_start(10)
        self.title_line.set_margin_end(10)
        self.title_line.set_ellipsize(Pango.EllipsizeMode.START)
        self.title_line.connect('notify::label',lambda w,_:w.set_tooltip_text(w.get_text()))
        self.location.add_named(self.title_line,'path')
        self.search=Gtk.SearchEntry(placeholder_text='Search this folder')
        self.search.connect('changed',self.filter_changed)
        self.search.connect('activate',self.open_match)
        self.location.add_named(self.search,'search')
        header.set_title_widget(self.location)
        loc=app.box(gap=2)
        header.pack_end(loc)
        loc.append(app.tool('system-search','Search this folder   Ctrl+F',self.toggle_search))
        self.sort_modes=(0,1,5,2,3,4)  # Drive order already uses saved ID 4.
        self.sort=Gtk.DropDown.new_from_strings(['Modified','Name A–Z','Name Z–A','Size','Type','Drive order'])
        self.sort.set_selected(self.sort_position(self.view))
        self.sort.connect('notify::selected',self.resort);loc.append(self.sort)
        self.toggle_btn=app.tool('view-list','Grid / List   Ctrl+1 / Ctrl+2',self.swap_view)
        loc.append(self.toggle_btn)
        self.zoom_label=app.label('','muted');self.zoom_label.set_tooltip_text('Ctrl + scroll · Ctrl + 0 resets')
        loc.append(self.zoom_label)
        if hasattr(host,'theme_button'):
            self.theme_btn=host.theme_button()
            loc.append(self.theme_btn)

        self.page=app.pad(app.box(True,3),4)
        self.set_child(self.page)
        bar=app.box(gap=3)
        bar.add_css_class('toolbar')
        self.page.append(bar)
        self.switcher=Gtk.DropDown.new_from_strings([])
        self.switcher.connect('notify::selected',self.switch)
        self.tab_buttons={};self.users=[];self.setting_model=False;self.search_hit=None
        self.after_listing=None
        self.snapshots=OrderedDict()
        self.tab_bar=app.box(gap=3)
        self.tab_scroll=Gtk.ScrolledWindow(hexpand=True,min_content_height=32,
            vscrollbar_policy=Gtk.PolicyType.NEVER)
        self.tab_scroll.set_child(self.tab_bar)
        bar.append(self.tab_scroll)
        self.tab_scroll.get_hadjustment().connect('changed',self.reveal_tab)
        bar.append(app.tool('document-edit','Customize active account',self.customize))

        main=app.box(gap=8)
        main.set_vexpand(True)
        self.page.append(main)
        side=app.box(True,3)
        side.add_css_class('side')
        main.append(side)
        self.nav={}
        for name,sym in zip(VIEWS,['folder','folder-publicshare','starred','document-open-recent','user-trash']):
            btn=app.button(name,lambda v=name:self.navigate(v),sym,'place')
            self.nav[name]=btn
            side.append(btn)
        side.append(Gtk.Separator())
        side.append(app.button('Search all',lambda:self.overview(True),'system-search','place'))
        side.append(app.button('Accounts',self.settings,'preferences-system','place'))
        side.append(app.button('Storage',self.overview,'drive-harddisk','place'))
        self.identity=app.label('','muted')
        self.quota=app.label('','muted')
        self.usage=Gtk.ProgressBar()
        for widget in (self.identity,self.usage,self.quota):
            widget.set_margin_start(9)
            widget.set_margin_end(9)
            if isinstance(widget,Gtk.Label):
                widget.set_width_chars(19)
                widget.set_max_width_chars(19)
                widget.connect('notify::label',lambda w,_:w.set_tooltip_text(w.get_text()))
            side.append(widget)
        body=app.box(True,3)
        body.set_hexpand(True)
        main.append(body)
        self.action_labels=[]
        def action(parent,name,fn,sym,style='flat'):
            b=app.button(name,fn,sym,style)
            b.set_tooltip_text(name)
            b.update_property([Gtk.AccessibleProperty.LABEL],[name])
            self.action_labels.append((b.get_child().get_last_child(),parent is bar))
            parent.append(b)
            self.buttons[name]=b
        action(bar,'Upload files',lambda:self.choose(False),'document-send','primary')
        action(bar,'Upload folder',lambda:self.choose(True),'folder-open')
        action(bar,'New folder',lambda:self.name_dialog(None),'folder-new')
        action(bar,'Paste',self.paste,'edit-paste')
        self.store=Gtk.StringList.new([])
        self.selection=Gtk.MultiSelection.new(self.store)
        self.selection.connect('selection-changed',lambda *_:self.controls())
        self.sc=sc=Gtk.ScrolledWindow(vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.get_hadjustment().connect('changed',self.fit_columns)
        sc.get_vadjustment().connect('value-changed',self.schedule_thumbnails)
        sc.get_vadjustment().connect('changed',self.schedule_thumbnails)
        sc.connect('map',self.schedule_thumbnails)
        wheel=Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect('scroll',self.wheel);sc.add_controller(wheel)
        self.build_view()
        overlay=Gtk.Overlay(vexpand=True);overlay.set_child(sc);body.append(overlay)
        mark=app.box(True,10);mark.add_css_class('empty-mark')
        mark.set_halign(Gtk.Align.CENTER);mark.set_valign(Gtk.Align.CENTER)
        mark.set_can_target(False)
        self.empty_icon=app.icon('folder',108)
        self.empty=Gtk.Label(xalign=.5)
        self.empty.connect('notify::label',self.style_empty)
        self.empty.bind_property('visible',mark,'visible',0)
        mark.append(self.empty_icon);mark.append(self.empty);overlay.add_overlay(mark)
        drop=Gtk.DropTarget.new(Gdk.FileList,Gdk.DragAction.COPY)
        drop.connect('drop',self.drop);sc.add_controller(drop)
        actions=app.box(gap=2);body.append(actions)
        actions.add_css_class('toolbar')
        self.count=app.label('','muted',True);actions.append(self.count)
        action(actions,'Download',self.download_selected,'folder-download')
        action(actions,'Copy',self.copy,'edit-copy')
        action(actions,'Rename',self.rename,'document-edit')
        action(actions,'Star',self.star,'starred')
        action(actions,'Trash',self.trash,'user-trash')
        action(actions,'Restore',self.restore,'edit-undo')
        action(actions,'Properties',self.properties,'document-properties')
        action(actions,'Play',lambda:self.play_video(self.selected()[0]),'media-playback-start','primary')
        action(actions,'Preview',lambda:self.preview(self.selected()[0]),'document-print-preview','primary')
        action(actions,'Open online',self.web,'web-browser')
        self.foot=foot=app.box(gap=6);self.page.append(foot)
        self.spinner=Gtk.Spinner();foot.append(self.spinner)
        self.status=app.label('','muted',True);foot.append(self.status)
        self.pause_btn=Gtk.Button(label='Pause')
        self.pause_btn.connect('clicked',self.pause)
        foot.append(self.pause_btn)
        self.stop=app.button('Stop transfer',self.cancel,'process-stop','flat');foot.append(self.stop)
        ctrl=Gtk.EventControllerKey()
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.connect('key-pressed',self.key);self.add_controller(ctrl)
        self.connect('close-request',self.closing)
        self.timer=GLib.timeout_add_seconds(30,self.poll)
        self.sweep_timer=GLib.timeout_add_seconds(48*3600,self.expire_previews)
        self.connect('map',self.watch_layout)
        self.discover()

    def watch_layout(self,*_):
        if not hasattr(self,'layout_handler'):
            self.layout_handler=self.get_surface().connect('layout',self.layout_controls)
        self.layout_controls()

    def layout_controls(self,*_):
        width=self.get_width()
        self.brand.set_visible(width>=900)
        self.zoom_label.set_visible(width>=1000)
        for label,upload in self.action_labels:
            label.set_visible(width>=(960 if upload else 1120))

    def show_search(self):
        self.location.set_visible_child_name('search')
        self.search.grab_focus()

    def close_search(self):
        self.search.set_text('')
        self.location.set_visible_child_name('path')

    def toggle_search(self):
        if self.location.get_visible_child()==self.search:
            self.close_search()
            self.list.grab_focus()
        else:
            self.show_search()

    def style_empty(self,label,*_):
        text=label.get_text()
        symbol={'Folder is empty':'folder','Trash is empty':'user-trash','No matches':'system-search'}.get(text)
        self.empty_icon.set_visible(bool(symbol))
        if symbol:self.empty_icon.set_from_icon_name(symbol+'-symbolic')
        attrs=Pango.AttrList()
        attrs.insert(Pango.attr_size_new_absolute((42 if symbol else 17)*Pango.SCALE))
        label.set_attributes(attrs)

    def pixels(self):
        sizes=(48,64,80,96,112,128,160,192) if self.grid else (20,26,32,40,48,64,80,96)
        return sizes[self.levels[self.grid]]

    def wheel(self,controller,dx,dy):
        state=controller.get_current_event_state()
        if state&Gdk.ModifierType.CONTROL_MASK:
            self.delta+=dy
            if abs(self.delta)>=.7:
                self.zoom(1 if self.delta<0 else -1)
                self.delta=0
            return True
        if state or not dy or controller.get_unit()!=Gdk.ScrollUnit.WHEEL:return False
        adj=self.sc.get_vadjustment()
        if adj.get_upper()<=adj.get_page_size():return False
        adj.set_value(adj.get_value()+dy*adj.get_page_size()**(2/3))
        return True

    def zoom(self,step):
        old=self.levels[self.grid]
        level=max(0,min(7,old+step)) if step else 2
        if old==level:return
        self.levels[self.grid]=level
        self.host.settings['drive_grid_size' if self.grid else 'drive_list_size']=level
        self.host.defer_zoom_save()
        if not self.zoom_tick:self.zoom_tick=self.add_tick_callback(self.resize_tiles)

    def resize_tiles(self,*_):
        self.zoom_tick=0
        px=self.pixels()
        self.zoom_label.set_text(f'{px} px')
        self.fit_columns()
        for line in tuple(self.bound):
            self.app.Pane.size_line(line,px,self.grid)
            self.show_thumbnail(line,line.photo.get_paintable())
        self.schedule_thumbnails()
        return False

    def fit_columns(self,*_):
        if self.grid and isinstance(self.list,Gtk.GridView):
            limit=max(1,min(16,(self.sc.get_width() or 900)//(max(84,self.pixels())+20)+1))
            if limit!=self.list.get_max_columns():self.list.set_max_columns(limit)

    def swap_view(self):
        adj=self.sc.get_vadjustment()
        anchor=int(len(self.filtered)*adj.get_value()/max(1,adj.get_upper()))
        self.grid=not self.grid
        self.host.settings['drive_grid']=self.grid
        self.host.defer_zoom_save()
        self.build_view()
        if anchor and anchor<len(self.filtered):self.list.scroll_to(anchor,Gtk.ListScrollFlags.NONE,None)
        self.list.grab_focus()

    def build_view(self):
        if self.list is not None:self.list.set_model(None)
        self.bound.clear()
        factory=Gtk.SignalListItemFactory()
        factory.connect('setup',self.setup_row,self.grid)
        factory.connect('bind',self.bind_row,self.grid)
        factory.connect('unbind',self.unbind_row)
        self.list=(Gtk.GridView(model=self.selection,factory=factory,min_columns=1,max_columns=8)
                   if self.grid else Gtk.ListView(model=self.selection,factory=factory))
        self.list.set_enable_rubberband(True)
        self.list.connect('activate',lambda _,i:self.open_row(self.filtered[i]) if i<len(self.filtered) else None)
        press=Gtk.GestureClick(button=1)
        press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        press.connect('pressed',self.pressed);press.connect('released',self.released)
        self.list.add_controller(press)
        right=Gtk.GestureClick(button=3)
        right.connect('pressed',self.context)
        self.list.add_controller(right)
        self.sc.set_child(self.list)
        self.fit_columns()
        self.toggle_btn.get_child().get_first_child().set_from_icon_name('view-list-symbolic' if self.grid else 'view-grid-symbolic')
        self.zoom_label.set_text(f'{self.pixels()} px')

    def hit(self,x,y):
        widget=self.list.pick(x,y,Gtk.PickFlags.DEFAULT)
        while widget and widget!=self.list:
            if widget in self.bound:return widget
            widget=widget.get_parent()
        return None

    def pressed(self,gesture,n,x,y):
        self.pending_click=None
        line=self.hit(x,y)
        state=gesture.get_current_event_state()
        if state&(Gdk.ModifierType.SHIFT_MASK|Gdk.ModifierType.CONTROL_MASK):return
        if not line:
            self.selection.unselect_all();return
        widget=self.list.pick(x,y,Gtk.PickFlags.DEFAULT)
        if widget==line.mark:
            i=line.file_index
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            if self.selection.is_selected(i):self.selection.unselect_item(i)
            else:self.selection.select_item(i,False)
        elif n==1 and self.host.settings.get('click')=='single':
            self.pending_click=(self.filtered,line.file_index)

    def released(self,gesture,n,x,y):
        hit=self.hit(x,y)
        target,self.pending_click=self.pending_click,None
        if target and target[0] is self.filtered and hit and hit.file_index==target[1]:
            def activate():
                if not self.closed and target[0] is self.filtered:self.open_row(self.filtered[target[1]])
            GLib.idle_add(activate)

    def context(self,gesture,n,x,y):
        if self.busy:return
        line=self.hit(x,y)
        if line and not self.selection.is_selected(line.file_index):self.selection.select_item(line.file_index,True)
        if not line:self.selection.unselect_all()
        rows=self.selected()
        pop=Gtk.Popover();pop.set_parent(self.sc)
        rect=Gdk.Rectangle();rect.x=int(x);rect.y=int(y);rect.width=rect.height=1;pop.set_pointing_to(rect)
        box=self.app.pad(self.app.box(True,2),4);pop.set_child(box)
        def add(name,symbol,action):
            def call():
                pop.popdown()
                if not self.busy and rows==self.selected():action()
            b=self.app.button(name,call,symbol,'flat');b.add_css_class('compact');box.append(b)
        if rows and self.view=='Trash':add('Restore','edit-undo',self.restore)
        elif rows:
            if len(rows)==1:
                movie=rows[0]['mimeType'].startswith('video/')
                add('Play video' if movie else 'Open','media-playback-start' if movie else 'document-open',lambda:self.open_row(rows[0]))
                add('Copy link','edit-copy',lambda:self.get_clipboard().set(self.link(rows[0])))
                if self.buttons['Rename'].get_sensitive():add('Rename…','document-edit',self.rename)
            if all(map(media_item,rows)):
                add('Download','folder-download',self.download_selected)
            add('Download to…','folder-download',self.download_dialog)
            add('Copy','edit-copy',self.copy)
            add('Unstar' if all(r.get('starred') for r in rows) else 'Star','starred',self.star)
            if self.buttons['Trash'].get_sensitive():add('Move to Drive Trash…','user-trash',self.trash)
        else:
            if self.writable():
                add('New folder…','folder-new',lambda:self.name_dialog(None))
                add('Upload files…','document-send',lambda:self.choose(False))
                add('Upload folder…','folder-open',lambda:self.choose(True))
                if self.host.clip:add('Paste','edit-paste',self.paste)
            add('Select All','edit-select-all',self.selection.select_all)
            add('Refresh','view-refresh',self.refresh)
        if len(rows)==1:add('Properties','document-properties',lambda:self.properties(rows[0]))
        pop.connect('closed',lambda p:GLib.timeout_add(350,p.unparent))
        pop.popup()

    def tooltip(self,line,x,y,keyboard,tip):
        if line not in self.bound or line.file_index>=len(self.filtered):return False
        tip.set_text(self.filtered[line.file_index]['name'])
        return True

    def schedule_thumbnails(self,*_):
        if self.closed or self.thumb_timer or not self.client:return
        self.thumb_timer=GLib.timeout_add(35,self.load_visible,priority=GLib.PRIORITY_LOW)

    def show_thumbnail(self,line,texture):
        line.photo.set_paintable(texture)
        line.pic.set_opacity(0 if texture else 1)
        line.pic.tag.set_visible(not texture and line.pic.tag.valid and self.pixels()>=48)
        line.play.set_visible(bool(texture and line.video and self.pixels()>=48))

    def load_visible(self):
        self.thumb_timer=0
        if self.closed or not self.list.get_mapped():return False
        height=self.list.get_height()
        candidates=[]
        now=time.monotonic()
        for line in tuple(self.bound):
            key=line.thumb_key
            if not key or not line.get_mapped() or line.photo.get_paintable():continue
            if key in self.inflight or self.retry.get(key,0)>now:continue
            ok,r=line.compute_bounds(self.list)
            if not ok or r.get_height()<=0:continue
            distance=max(-r.get_y()-r.get_height(),r.get_y()-height)
            if distance>self.pixels():continue
            candidates.append((distance>=0,r.get_y(),r.get_x(),line))
        for _,y,x,line in sorted(candidates,key=lambda c:c[:3]):
            key=line.thumb_key
            if key in self.cache:
                self.cache.move_to_end(key)
                self.show_thumbnail(line,self.cache[key])
                continue
            if len(self.inflight)>=4:break
            if key in self.inflight:continue
            self.inflight.add(key)
            url=self.filtered[line.file_index]['thumbnailLink']
            self.app.async_task(lambda url=url:thumbnail_pixels(self.thumb_local,url),
                                lambda pix,err,k=key:self.thumbnail_done(k,pix),self.thumb_pool)
        return False

    def thumbnail_done(self,key,pix):
        self.inflight.discard(key)
        if self.closed:return
        if key[0] is self.client:
            if pix is not None:
                texture=Gdk.Texture.new_for_pixbuf(pix)
                self.cache[key]=texture
                while len(self.cache)>96:self.cache.popitem(last=False)
                self.retry.pop(key,None)
                # GTK recycles cells while scrolling. Match account, ID and version.
                for line in tuple(self.bound):
                    if line.thumb_key==key:self.show_thumbnail(line,texture)
            else:
                self.retry[key]=time.monotonic()+30
                if len(self.retry)>128:self.retry.pop(next(iter(self.retry)))
        self.schedule_thumbnails()

    def unbind_row(self,_,item):
        line=item.get_child()
        if line is None:return
        self.bound.discard(line)
        line.thumb_key=None
        line.photo.set_paintable(None)

    def setup_row(self,_,item,grid):
        self.make_tile(item,grid,self.pixels(),self.tooltip)
        line=item.get_child()
        frame=line.pic.get_parent()
        line.thumb_key=None;line.video=False
        line.photo=Gtk.Picture(can_target=False,can_shrink=True,content_fit=Gtk.ContentFit.CONTAIN)
        frame.add_overlay(line.photo)
        frame.set_clip_overlay(line.photo,True)
        if grid:
            frame.remove_overlay(line.mark)
            frame.add_overlay(line.mark)
        line.play=Gtk.Label(label='▶',can_target=False,visible=False,
                            halign=Gtk.Align.END,valign=Gtk.Align.END)
        line.play.set_css_classes(['format-tag','media'])
        frame.add_overlay(line.play)
        line.star=self.app.label('★','accent')
        line.star.set_can_target(False)
        line.star.set_halign(Gtk.Align.END);line.star.set_valign(Gtk.Align.START)
        line.pic.get_parent().add_overlay(line.star)
        source=Gtk.DragSource(actions=Gdk.DragAction.COPY)
        def prepare(*_):
            self.pending_click=None
            i=item.get_position()
            if self.busy or self.view=='Trash' or i>=len(self.filtered):return None
            if not self.selection.is_selected(i):self.selection.select_item(i,True)
            self.drag_rows=self.selected()
            return Gdk.ContentProvider.new_for_value(self.drag_key)
        source.connect('prepare',prepare)
        source.connect('drag-end',lambda *_:self.drag_rows.clear())
        line.add_controller(source)

    def bind_row(self,_,item,grid):
        line=item.get_child();line.file_index=item.get_position()
        self.bound.add(line)
        self.app.Pane.size_line(line,self.pixels(),grid);self.app.Pane.update_mark(item)
        self.paint_row(line,grid)

    def paint_row(self,line,grid):
        row=self.filtered[line.file_index];px=self.pixels()
        name=row['name'];mt=row['mimeType']
        if folder(row):
            style={'pictures':'folder-pictures','photos':'folder-pictures','videos':'folder-videos',
                   'music':'folder-music','downloads':'folder-download','documents':'folder-documents'}
            line.pic.set_from_icon_name(style.get(name.casefold(),'folder'))
            ext=''
        else:
            native={'document':('application/msword','DOC'),'spreadsheet':('application/vnd.ms-excel','XLS'),
                    'presentation':('application/vnd.ms-powerpoint','PPT')}
            mt,ext=native.get(mt.removeprefix(NATIVE),(mt,Path(name).suffix[1:].upper()))
            line.pic.set_from_gicon(self.app.themed_file_icon(mt))
        tag=line.pic.tag;tag.valid=ext.isalnum() and len(ext)<=5
        tag.set_visible(tag.valid and px>=48)
        if tag.valid:
            tag.set_text(ext)
            group='paper' if ext in ('PDF','PPT','PPTX') else 'code' if ext in ('XLS','XLSX','PY','JS','JSON') else 'media' if mt.split('/')[0] in ('video','audio','image') else 'doc'
            tag.set_css_classes(['format-tag',group])
        line.text.set_text(name);line.star.set_visible(bool(row.get('starred')))
        line.video=mt.startswith('video/')
        key=None
        if row.get('thumbnailLink') and (line.video or mt.startswith('image/')):
            key=(self.client,row['id'],row.get('thumbnailVersion'),row.get('modifiedTime'))
        line.thumb_key=key
        self.show_thumbnail(line,self.cache.get(key))
        if key and key not in self.cache:self.schedule_thumbnails()
        if not grid:
            line.size.set_text(GLib.format_size(int(row['size'])) if 'size' in row else '')
            line.date.set_text(row.get('modifiedTime','')[:10])

    def selected(self):
        mask=self.selection.get_selection()
        return [self.filtered[mask.get_nth(i)] for i in range(mask.get_size())]

    @property
    def parent_id(self):
        if self.trail:return self.trail[-1]['id']
        return 'root' if self.view=='My Drive' else None

    def writable(self):
        return (self.client and not self.busy and self.view!='Trash' and self.parent_id and
                (not self.trail or self.trail[-1].get('capabilities',{}).get('canAddChildren',True)))

    def controls(self):
        if not hasattr(self,'stop'):return
        if self.resetting:return
        rows=self.selected()
        self.count.set_text(f'{len(self.filtered)} items'+(f'  ·  {len(rows)} selected' if rows else ''))
        self.next_btn.set_sensitive(bool(self.forward_stack) and not self.busy)
        one=len(rows)==1;trash=self.view=='Trash'
        movie=one and rows[0]['mimeType'].startswith('video/')
        for key,b in self.buttons.items():
            allowed=bool(rows)
            if key in ('Upload files','Upload folder','New folder','Paste'):allowed=bool(self.writable())
            if key in ('Rename','Open online','Properties'):allowed=one
            if key=='Rename' and one:allowed=rows[0].get('capabilities',{}).get('canRename',True)
            if key=='Trash':allowed=allowed and all(r.get('capabilities',{}).get('canTrash',True) for r in rows)
            b.set_sensitive(allowed and not self.busy)
            visible=(key=='Restore')==trash
            if key=='Properties':visible=True
            if key=='Play':visible=movie and not trash
            if key=='Preview':visible=one and readable(rows[0]) and not trash
            if key=='Open online' and (movie or (one and readable(rows[0]))):visible=False
            b.set_visible(visible)
        self.stop.set_visible(self.writing);self.pause_btn.set_visible(self.writing)
        self.back_btn.set_sensitive(bool(self.trail) and not self.busy)
        self.switcher.set_sensitive(not self.busy)
        self.tab_bar.set_sensitive(not self.busy)
        for view,b in self.nav.items():
            self.app.toggle(b,'active',view==self.view)
            b.set_sensitive(self.client is not None and not self.busy)
        self.spinner.set_spinning(self.busy)

    def say(self,msg):
        self.status.set_text(msg);self.status.set_tooltip_text(msg)
        self.foot.set_visible(bool(msg) or self.busy)

    def work(self,fn,done,msg,transfer=False,on_error=None):
        if self.busy:return
        self.resume.set();self.pause_btn.set_label('Pause')
        self.busy=True;self.writing=transfer;self.cancelled=False
        if msg:self.say(msg)
        self.controls()
        def finish(value,error):
            self.busy=self.writing=False
            if self.closed:return
            self.controls()
            if error:
                self.say(error+' · Refresh to check completed items.' if transfer else error)
                if on_error:on_error()
                if not self.rows:self.empty.set_text('Could not load · Refresh to retry')
            else:done(value)
        self.app.async_task(fn,finish)

    colors={'Iris':'#b09aff','Sky':'#69baff','Mint':'#5ed7ae','Amber':'#ffbf70','Rose':'#ff8da8','Ocean':'#52d2e4','Lime':'#acd76f','Coral':'#ff9379'}

    def reveal_tab(self,*_):
        if not self.client:return
        btn=self.tab_buttons.get(self.client.account)
        if not btn:return
        ok,rect=btn.compute_bounds(self.tab_bar)
        if ok:self.tab_scroll.get_hadjustment().clamp_page(rect.get_x(),rect.get_x()+rect.get_width())

    def profile(self,key):
        return self.host.settings.setdefault('drive_profiles',{}).setdefault(key,{})

    def tab_name(self,key):
        return self.profile(key).get('name') or self.emails[key].split('@')[0]

    def make_tabs(self):
        self.app.clear(self.tab_bar)
        self.tab_buttons={}
        for i,key in enumerate(self.users):
            profile=self.profile(key)
            color=self.colors.get(profile.get('color'),list(self.colors.values())[i%len(self.colors)])
            btn=self.app.button(self.tab_name(key),lambda n=i:self.switcher.set_selected(n),css='flat')
            line=btn.get_child()
            line.get_first_child().set_max_width_chars(13)
            line.get_first_child().set_width_chars(min(13,len(self.tab_name(key))))
            dot=Gtk.Label();dot.set_markup(f'<span foreground="{color}">●</span>')
            line.prepend(dot)
            drop=Gtk.DropTarget.new(str,Gdk.DragAction.COPY)
            drop.connect('drop',lambda _,value,x,y,k=key:self.cross_drop(k,value))
            btn.add_controller(drop)
            self.tab_bar.append(btn);self.tab_buttons[key]=btn
        self.mark_tabs()

    def mark_tabs(self):
        for key,btn in self.tab_buttons.items():
            self.app.toggle(btn,'active',bool(self.client and key==self.client.account))
            trail=self.profile(key).get('path',[])
            path=' / '.join(['My Drive']+[r['name'] for r in trail])
            btn.set_tooltip_text(self.emails[key]+'\n'+path+'\nDrop here to copy')

    def customize(self):
        if not self.client:return
        key=self.client.account
        profile=self.profile(key)
        win=Gtk.Window(title='Customize account',transient_for=self,modal=True,default_width=380)
        body=self.app.pad(self.app.box(True,12),20);win.set_child(body)
        body.append(self.app.label(self.emails[key],'accent'))
        name=Gtk.Entry(text=profile.get('name',''),placeholder_text='Tab name',max_length=30)
        body.append(name)
        options=list(self.colors)
        color=Gtk.DropDown.new_from_strings(options)
        color.set_selected(options.index(profile['color']) if profile.get('color') in options else self.users.index(key)%len(options))
        body.append(color)
        def save():
            profile.update(name=name.get_text().strip(),color=options[color.get_selected()])
            self.host.save();self.make_tabs();win.destroy()
        body.append(self.app.button('Save',save,css='primary'));win.present()

    def remember(self):
        if not self.client or self.view!='My Drive':return
        profile=self.profile(self.client.account)
        path=[{k:r[k] for k in ('name','id','capabilities') if k in r} for r in self.trail]
        if profile.get('path')!=path:
            profile['path']=path;self.host.defer_zoom_save()
            self.mark_tabs()

    def cross_drop(self,key,value):
        if (value!=self.drag_key or self.busy or not self.drag_rows or not self.client
                or key==self.client.account or self.view=='Trash'):return False
        rows=list(self.drag_rows);source=self.client
        self.snapshots.pop(key,None)
        path=self.profile(key).get('path',[])
        dest=path[-1]['id'] if path else 'root'
        title=' / '.join(['My Drive']+[r['name'] for r in path])
        def send():
            if self.busy or self.client is not source:raise ValueError('Account changed. Retry the copy.')
            def run():
                target=Drive(key)
                try:
                    if dest!='root':
                        meta=target.call('GET',BASE+'files/'+file_id({'id':dest}),
                            params={'fields':'trashed,capabilities(canAddChildren)','supportsAllDrives':'true'})
                        if meta.get('trashed') or not meta.get('capabilities',{}).get('canAddChildren'):
                            raise ValueError('Open a writable destination folder first.')
                    return source.copy_to(target,rows,dest,self.report)
                finally:target.session.close()
            self.work(run,lambda n:self.say(f'{n} copied to '+self.tab_name(key)),'Copying between accounts…',True)
        self.app.Dinuu.ask(self,'Copy between accounts?',
            f'{len(rows)} selected from {self.emails[source.account]}\nTo {self.emails[key]}\n{title}\n\nOriginals stay in place. Google documents export as Office files or PDF. Sharing and history are not copied. Stopping keeps completed copies.',
            'Copy',send)
        return True

    def discover(self):
        def ready(found):
            self.users=list(found);self.emails=found
            self.tab_scroll.set_visible(bool(found))
            self.make_tabs()
            self.setting_model=True
            self.switcher.set_model(Gtk.StringList.new(list(found.values())))
            last=self.host.settings.get('drive_current')
            if found:self.switcher.set_selected(self.users.index(last) if last in found else 0)
            self.setting_model=False
            if not found:
                self.empty.set_text('Connect Google in Accounts, enable Files, then refresh.')
                self.say('No connected Google Drive')
            else:self.switch(self.switcher,None)
        self.empty.set_text("Loading…")
        self.work(accounts,ready,'Checking Ubuntu Online Accounts…')

    def switch(self,combo,_):
        i=combo.get_selected()
        if self.setting_model or i>=len(self.users) or self.busy:return
        key=self.users[i]
        if self.player:self.player.close()
        self.host.drive_clip=None;self.host.clip_status()
        self.parents.clear();self.forward_stack.clear()
        self.last_listing=0;self.last_quota=0
        self.cache.clear();self.retry.clear();self.drag_rows=[];self.restore_id=None
        self.pending_click=None
        if self.client:
            self.client.session.close()
            self.pending_upload=None
        self.client=Drive(key)
        self.host.settings['drive_current']=key;self.host.defer_zoom_save()
        self.identity.set_text(self.emails[key]);self.mark_tabs()
        self.reveal_tab()
        self.quota.set_text('');self.usage.set_fraction(0)
        if self.search_hit:
            row=self.search_hit;self.search_hit=None
            self.show_hit(row)
        else:self.navigate('My Drive',list(self.profile(key).get('path',[])),switching=True)

    def choose_hit(self,key,row):
        if self.busy:return
        if self.client.account==key:self.show_hit(row)
        else:
            self.search_hit=row
            self.switcher.set_selected(self.users.index(key))

    def show_hit(self,row):
        if folder(row):self.navigate('My Drive',[row])
        else:
            self.after_listing=row
            self.navigate('My Drive',list(self.profile(self.client.account).get('path',[])))

    def overview(self,search=False):
        if not self.client or self.busy:return
        import itertools
        ui=self.app
        win=Gtk.Window(title='Search all accounts' if search else 'Storage overview',
            transient_for=self,modal=True,destroy_with_parent=True,default_width=660,default_height=480)
        body=ui.pad(ui.box(True,12),18);win.set_child(body)
        query=Gtk.SearchEntry(placeholder_text='File or folder name · press Enter')
        if search:body.append(query)
        info=ui.label('Search by name across connected accounts','accent');body.append(info)
        sc=Gtk.ScrolledWindow(vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
        results=ui.box(True,7);sc.set_child(results);body.append(sc)
        pool=ThreadPoolExecutor(2,thread_name_prefix='drive-summary')
        stop=Event()
        def dispose(*_):
            stop.set();pool.shutdown(wait=False,cancel_futures=True)
        win.connect('unrealize',dispose)
        def start(*_):
            term=query.get_text().strip()
            if search and not term:return
            ui.clear(results);query.set_sensitive(False)
            info.set_text('Checking accounts…')
            values={};failed=[]
            def fetch(key):
                if stop.is_set():return
                api=Drive(key)
                try:
                    if not search:return api.quota()
                    return list(itertools.islice(api.listing('My Drive',None,term),101))
                finally:api.session.close()
            def done(key,data,error):
                if stop.is_set() or self.closed:return
                group=ui.box(True,4);results.append(group)
                group.append(ui.label(self.tab_name(key)+'   ·   '+self.emails[key],'accent'))
                if error or (not search and not data):
                    failed.append(key);group.append(ui.label('Unavailable · Check account access','muted'))
                elif search:
                    values[key]=len(data[:100])
                    if not data:group.append(ui.label('No matches','muted'))
                    if len(data)>100:group.append(ui.label('First 100 results · refine your search','muted'))
                    def page(offset=0):
                        for row in data[offset:min(offset+10,100)]:
                            def open_item(r=row):
                                win.destroy();self.choose_hit(key,r)
                            b=ui.button(row['name'],open_item,'folder' if folder(row) else 'text-x-generic','flat')
                            b.set_tooltip_text(row['name']);group.append(b)
                        if offset+10<min(len(data),100):
                            more=ui.button('Show more',lambda:(group.remove(more),page(offset+10)),'go-down','flat')
                            group.append(more)
                    page()
                else:
                    used=int(data.get('usage',0));limit=int(data.get('limit',0))
                    values[key]=(used,limit)
                    group.append(ui.label(GLib.format_size(used)+' used'+(' / '+GLib.format_size(limit) if limit else ' · limit unavailable')))
                    if limit:group.append(Gtk.ProgressBar(fraction=min(1.,used/limit)))
                count=len(values)+len(failed)
                if count<len(self.users):
                    info.set_text(f'Checked {count} of {len(self.users)}');return
                if search:
                    info.set_text(f'{sum(values.values())} matches · {len(failed)} unavailable')
                    query.set_sensitive(True);query.grab_focus()
                else:
                    total=sum(u for u,l in values.values())
                    cap=sum(l for u,l in values.values())
                    info.set_text(GLib.format_size(total)+' used · '+GLib.format_size(cap)+
                        f' known limits · {len(failed)} unavailable')
            for key in self.users:
                ui.async_task(lambda k=key:fetch(k),lambda data,err,k=key:done(k,data,err),pool)
        win.present()
        if search:query.connect('activate',start);query.grab_focus()
        else:start()
        return win

    def launch_external(self,launch,message):
        # Desktop activation can wait on the portal, browser or account service.
        # Keep it separate from both the GTK loop and the file transfer queue.
        if self.closed or getattr(self,'launch_pending',False):return
        self.launch_pending=True
        self.say('Opening…')
        def finished(_,error):
            self.launch_pending=False
            if not self.closed:
                self.say('Could not open application. Please try again.' if error else message)
        self.app.async_task(launch,finished)

    def settings(self):
        self.launch_external(lambda:Gio.Subprocess.new(
            ['/usr/bin/gnome-control-center','online-accounts'],Gio.SubprocessFlags.NONE),
            'Enable Files for Google, then reopen this window.')

    def sort_position(self,view):
        settings=self.host.settings
        fallback=settings.get('sort',1)
        mode=(settings.get('drive_recent_sort',4) if view=='Recent' else
              settings.get('drive_sort',5 if fallback==4 else fallback))
        return self.sort_modes.index(mode)

    def navigate(self,view,trail=None,*,returning=False,switching=False):
        if self.busy:return
        if trail is None:self.parents.clear()
        if not returning:self.forward_stack.clear()
        self.view=view;self.trail=trail or []
        self.resetting=True
        self.sort.set_selected(self.sort_position(view))
        self.title_line.set_text('  /  '.join([view]+[r['name'] for r in self.trail]))
        self.close_search()
        self.selection.unselect_all()
        self.resetting=False
        if switching:
            snap=self.snapshots.get(self.client.account)
            if snap and snap[0]==self.parent_id and time.monotonic()-snap[1]<30:
                _,self.last_listing,self.rows,quota_text,usage,self.last_quota=snap
                self.quota.set_text(quota_text);self.usage.set_fraction(usage)
                self.render()
                self.sc.get_vadjustment().set_value(0)
                self.say('')
                return
        self.rows=[];self.render()
        self.sc.get_vadjustment().set_value(0)
        self.empty.set_text('Loading…')
        self.refresh()

    def refresh(self,message='',*,quiet=False):
        if self.busy:return
        if not self.client:self.discover();return
        if message:self.parents.clear();self.forward_stack.clear()
        client,view,parent=self.client,self.view,self.parent_id
        self.snapshots.pop(client.account,None)
        hit,self.after_listing=self.after_listing,None
        need_quota=bool(message) or not self.last_quota or time.monotonic()-self.last_quota>90
        def read():
            rows=list(client.listing(view,parent))
            if not need_quota:return rows,{}
            try:quota=client.quota()
            except (GLib.Error,ValueError):quota={}
            return rows,quota
        def done(result):
            self.remember()
            self.last_listing=time.monotonic()
            new_rows,quota=result
            # Signed URLs rotate even when the item did not change.
            if len(self.rows)==len(new_rows):
                for prev,new in zip(self.rows,new_rows):
                    if prev['id']==new['id'] and prev.get('thumbnailLink') and new.get('thumbnailLink'):
                        prev['thumbnailLink']=new['thumbnailLink']
            self.retry.clear()
            self.schedule_thumbnails()
            if self.rows!=new_rows or not new_rows:
                self.rows=new_rows
                self.render(self.restore_id)
            self.restore_id=None
            used=int(quota.get('usage',0));limit=int(quota.get('limit',0))
            if quota:self.quota.set_text(GLib.format_size(used)+' used'+(' / '+GLib.format_size(limit) if limit else ''))
            if quota:
                self.last_quota=time.monotonic()
                self.usage.set_fraction(min(1,used/limit) if limit else 0)
            if view=='My Drive' and len(self.rows)<=500:
                self.snapshots[client.account]=(parent,self.last_listing,self.rows,
                    self.quota.get_text(),self.usage.get_fraction(),self.last_quota)
                while len(self.snapshots)>8:self.snapshots.popitem(last=False)
            self.say(message)
            if hit:
                self.preview(hit)
            elif self.pending_upload:
                paths,self.pending_upload=self.pending_upload,None
                self.offer_upload(paths)
        self.work(read,done,'' if quiet else 'Refreshing Google Drive…')

    def expire_previews(self):
        self.snapshots.clear()
        self.cache.clear();self.retry.clear();self.parents.clear()
        return not self.closed

    def poll(self):
        if self.closed:return False
        for key,snap in list(self.snapshots.items()):
            if time.monotonic()-snap[1]>=30:self.snapshots.pop(key,None)
        if not self.client and not self.busy and self.is_active():self.discover()
        elif self.client and self.is_active() and not self.busy and not self.selected() and not self.search.get_text():
            # Check the active idle folder, not the whole account. Large listings
            # are paged and should not keep the file browser busy.
            if len(self.rows)<=400 or time.monotonic()-self.last_listing>=85:
                self.refresh(quiet=True)
        return True

    def resort(self,*_):
        if self.resetting:return
        self.host.settings['drive_recent_sort' if self.view=='Recent' else 'drive_sort']=self.sort_modes[self.sort.get_selected()]
        self.host.defer_zoom_save()
        self.render()

    def filter_changed(self,*_):
        if self.filter_timer:GLib.source_remove(self.filter_timer);self.filter_timer=0
        if not self.resetting:
            def apply():
                self.filter_timer=0
                self.render()
                self.sc.get_vadjustment().set_value(0)
                return False
            self.filter_timer=GLib.timeout_add(75,apply)

    def open_match(self,*_):
        if self.filter_timer:
            GLib.source_remove(self.filter_timer);self.filter_timer=0
            self.render()
        if self.filtered:self.open_row(self.filtered[0])

    def render(self,reveal=None):
        term=self.search.get_text().casefold().strip()
        keep={r['id'] for r in self.selected()} if not reveal else {reveal}
        rows=[r for r in self.rows if term in r['name'].casefold()]
        mode=self.sort_modes[self.sort.get_selected()]
        if mode!=4:
            if mode in (1,5):
                rows.sort(key=lambda r:GLib.utf8_collate_key_for_filename(r['name'].casefold(),-1),reverse=mode==5)
            else:
                key={0:lambda r:r.get('modifiedTime',''),2:lambda r:int(r.get('size',0)),
                     3:lambda r:(r['mimeType'],r['name'].casefold())}[mode]
                rows.sort(key=key,reverse=(mode in (0,2))!=bool(self.host.settings.get('reverse')))
            if self.host.settings.get('folders',True):rows.sort(key=lambda r:not folder(r))
        if term:rows.sort(key=lambda r:(r['name'].casefold()!=term,not r['name'].casefold().startswith(term)))
        self.resetting=True
        self.selection.unselect_all()
        self.filtered=rows
        # The model indexes positions. Keep existing GTK tiles and replace
        # their contents, including the account-specific preview and badge.
        old=self.store.get_n_items()
        if len(rows)!=old:
            self.store.splice(min(old,len(rows)),max(0,old-len(rows)),['']*max(0,len(rows)-old))
        for line in tuple(self.bound):
            if line.file_index<min(old,len(rows)):self.paint_row(line,self.grid)
        for i,row in enumerate(rows):
            if row['id'] in keep:
                self.selection.select_item(i,False)
                if reveal:self.list.scroll_to(i,Gtk.ListScrollFlags.FOCUS,None)
        self.resetting=False
        self.empty.set_visible(not self.filtered)
        self.empty.set_text('Loading…' if self.busy else ('No matches' if term else ('Trash is empty' if self.view=='Trash' else 'Folder is empty')))
        self.controls()

    def back(self):
        if not self.trail or self.busy:return
        child=self.trail[-1]
        self.forward_stack.append(child)
        prev=self.parents.pop() if self.parents else None
        if prev and prev[0]==child['id'] and time.monotonic()-prev[1]<45:
            self.trail=self.trail[:-1];self.remember()
            self.title_line.set_text('  /  '.join([self.view]+[r['name'] for r in self.trail]))
            self.resetting=True;self.search.set_text(prev[3]);self.resetting=False
            self.location.set_visible_child_name('search' if prev[3] else 'path')
            self.rows=prev[2];self.render(child['id'])
            self.say('')
        else:
            self.restore_id=child['id']
            self.navigate(self.view,self.trail[:-1],returning=True)
        self.list.grab_focus()

    def forward(self):
        if not self.busy and self.forward_stack:self.open_row(self.forward_stack.pop(),True)

    def open_row(self,row,returning=False):
        if self.busy or self.view=='Trash':return
        if folder(row):
            self.parents.append((row['id'],time.monotonic(),self.rows,self.search.get_text()))
            self.parents=self.parents[-6:]
            self.navigate(self.view,self.trail+[row],returning=returning)
            self.list.grab_focus()
        else:self.preview(row)

    def properties(self,row=None,parent=None):
        from datetime import datetime
        if row is None:
            if len(self.selected())!=1:return
            row=self.selected()[0]
        dialog=Gtk.Window(transient_for=parent or self,modal=True,title='Properties',
                          default_width=510,default_height=520,destroy_with_parent=True)
        outer=self.app.pad(self.app.box(True,12),18);dialog.set_child(outer)
        header=self.app.box(gap=12);outer.append(header)
        picture=Gtk.Image(pixel_size=56)
        picture.set_from_gicon(self.app.themed_file_icon('inode/directory' if folder(row) else row['mimeType']))
        header.append(picture)
        title=Gtk.Label(label=row['name'],xalign=0,wrap=True,selectable=True,hexpand=True,max_width_chars=36)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR);title.add_css_class('title-3');header.append(title)
        area=Gtk.ScrolledWindow(vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
        outer.append(area)
        fields=self.app.box(True,10);area.set_child(fields)
        note=self.app.label('Loading details…','muted',True)
        bottom=self.app.box(gap=6);bottom.append(note)
        bottom.append(self.app.button('Close',dialog.close,'window-close','flat'));outer.append(bottom)
        def field(name,value):
            if value is None or value=='':return
            line=self.app.box(gap=12)
            key=self.app.label(name,'muted');key.set_width_chars(13);key.set_valign(Gtk.Align.START)
            line.append(key)
            val=Gtk.Label(label=str(value),xalign=0,wrap=True,selectable=True,hexpand=True,max_width_chars=36)
            val.set_wrap_mode(Pango.WrapMode.WORD_CHAR);line.append(val);fields.append(line)
        def show(info):
            self.app.clear(fields)
            field('Type','Folder' if folder(info) else info['mimeType'])
            if 'size' in info:
                n=int(info['size'])
                field('Size',f'{GLib.format_size(n)}  ({n:,} bytes)')
            data=info.get('videoMediaMetadata') or info.get('imageMediaMetadata') or {}
            if data.get('width') and data.get('height'):
                field('Dimensions',f"{data['width']} × {data['height']} px")
            if data.get('durationMillis'):
                seconds=int(data['durationMillis'])/1000
                field('Duration',f'{int(seconds//3600):02}:{int(seconds//60)%60:02}:{seconds%60:06.3f}')
            field('Camera',' '.join(filter(None,[data.get('cameraMake'),data.get('cameraModel')])))
            field('Taken',data.get('time'))
            field('Drive view',self.title_line.get_text())
            for label,key in [('Created','createdTime'),('Modified','modifiedTime')]:
                if info.get(key):
                    dt=datetime.fromisoformat(info[key].replace('Z','+00:00')).astimezone()
                    field(label,dt.strftime('%d %b %Y, %H:%M:%S %Z'))
            field('Owner',', '.join(o.get('displayName','') for o in info.get('owners',[])))
            if 'shared' in info:field('Shared','Yes' if info['shared'] else 'No')
            if 'starred' in info:field('Starred','Yes' if info['starred'] else 'No')
            field('Description',info.get('description'))
        show(row);dialog.present()
        api=Drive(self.client.account)
        api.token,api.until=self.client.token,self.client.until
        def read():
            try:
                return api.call('GET',BASE+'files/'+file_id(row),params={'supportsAllDrives':'true',
                    'fields':'mimeType,size,createdTime,modifiedTime,owners(displayName),starred,shared,description,videoMediaMetadata,imageMediaMetadata(width,height,cameraMake,cameraModel,time)'})
            finally:api.session.close()
        def done(info,err):
            if not dialog.get_visible():return
            if info:show(info)
            note.set_text('Some details unavailable' if err else 'Google Drive')
        self.app.async_task(read,done)
        return dialog

    def play_video(self,row,*,muted=False):
        if not row.get('capabilities',{}).get('canDownload',True):
            self.say('The owner has restricted access to this video.');return
        if not int(row.get('size') or 0):
            self.say('No playable video data is available.');return
        if self.player:
            if self.player.file_id==row['id'] and self.player.present():return self.player
            self.player.close()
        try:self.player=PlayerProcess(self,row,muted)
        except OSError:
            self.say('Could not start the video player.');return
        return self.player

    def _player_window(self,row,*,muted=False):
        try:source=VideoStream(self.client,row)
        except (ValueError,OSError) as exc:self.say(str(exc));return
        # Use a normal top-level window. Some window managers constrain modal
        # dialogs to the parent bounds and ignore fullscreen requests.
        dialog=Gtk.Window(application=self.get_application(),title='Dinuu · Video player',
                          default_width=900,default_height=570)
        self.player=dialog
        body=Gtk.Overlay();dialog.set_child(body)
        bar=self.app.pad(self.app.box(gap=6),6)
        bar.add_css_class('dim');bar.set_valign(Gtk.Align.START)
        bar.append(self.app.icon('video-x-generic',20))
        name=self.app.label(row['name'],'',True);name.set_max_width_chars(55);bar.append(name)
        status=self.app.label('Buffering…','muted');bar.append(status)
        timers={'hide':0,'click':0,'seek':0}
        pending_seek=None
        def cancel(kind):
            if timers[kind]:
                GLib.source_remove(timers[kind]);timers[kind]=0
        def show_controls(*_):
            if self.player!=dialog:return
            cancel('hide')
            bar.set_visible(True);controls.set_visible(True)
            def hide():
                timers['hide']=0
                if (dialog.is_fullscreen() and media.get_playing() and
                        not any(w.get_state_flags()&Gtk.StateFlags.PRELIGHT for w in (controls,bar))):
                    bar.set_visible(False);controls.set_visible(False)
                return False
            if dialog.is_fullscreen():timers['hide']=GLib.timeout_add(2200,hide)
        def fullscreen(*_):
            cancel('click')
            if dialog.is_fullscreen():dialog.unfullscreen()
            else:dialog.fullscreen()
        self.download_button=self.app.button('Download',self.request_download,'folder-download','primary')
        bar.append(self.download_button)
        bar.append(self.app.tool('document-properties','Properties   Alt+Enter',lambda:self.properties(row,dialog)))
        full=self.app.tool('view-fullscreen','Fullscreen   F / F11',fullscreen)
        bar.append(full);bar.append(self.app.tool('window-close','Close   Esc',dialog.close))
        media=Gtk.MediaFile.new_for_file(Gio.File.new_for_uri(source.url))
        media.set_muted(muted)
        video=Gtk.Picture(paintable=media,can_shrink=True,content_fit=Gtk.ContentFit.CONTAIN,
                          hexpand=True,vexpand=True)
        video.set_size_request(360,220)
        body.set_child(video);body.add_overlay(bar)
        controls=Gtk.MediaControls(media_stream=media)
        controls.add_css_class('dim');controls.set_valign(Gtk.Align.END)
        body.add_overlay(controls)
        def layout(*_):
            if self.player!=dialog:return
            active=dialog.is_fullscreen()
            full.get_child().get_first_child().set_from_icon_name('view-restore-symbolic' if active else 'view-fullscreen-symbolic')
            full.set_tooltip_text('Exit fullscreen   Esc' if active else 'Fullscreen   F / F11')
            video.set_margin_top(0 if active else 56)
            video.set_margin_bottom(0 if active else 56)
            show_controls()
        dialog.connect('notify::fullscreened',layout)
        layout()
        motion=Gtk.EventControllerMotion()
        motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        motion.connect('motion',show_controls);body.add_controller(motion)
        dialog.file_id=row['id'];dialog.stream_source=source;dialog.media=media
        def update(*_):
            if self.player!=dialog:return
            show_controls()
            if media.get_error():
                status.set_text(source.error or 'Playback failed. Check the network or video format.')
            elif media.is_seeking():status.set_text('Seeking…')
            elif media.get_ended():status.set_text('Finished')
            elif media.is_prepared():status.set_text('' if media.get_playing() else 'Paused')
        for prop in ('prepared','error','playing','ended','seeking'):
            media.connect('notify::'+prop,update)
        def perform_seek():
            nonlocal pending_seek
            timers['seek']=0
            if self.player==dialog and pending_seek is not None:media.seek(pending_seek)
            pending_seek=None
            return False
        def keys(_,key,code,mods):
            nonlocal pending_seek
            k=Gdk.keyval_to_lower(key)
            if mods&Gdk.ModifierType.ALT_MASK and k in (Gdk.KEY_Return,Gdk.KEY_KP_Enter):self.properties(row,dialog)
            elif k==Gdk.KEY_space:
                if media.get_playing():media.pause()
                else:
                    if media.get_ended():media.seek(0)
                    media.play()
            elif k in (Gdk.KEY_f,Gdk.KEY_F11):fullscreen()
            elif k==Gdk.KEY_m:media.set_muted(not media.get_muted())
            elif k==Gdk.KEY_Escape:
                if dialog.is_fullscreen():dialog.unfullscreen()
                else:dialog.close()
            elif k in (Gdk.KEY_Left,Gdk.KEY_Right) and media.is_seekable():
                offset=5_000_000 if k==Gdk.KEY_Right else -5_000_000
                base=media.get_timestamp() if pending_seek is None else pending_seek
                pending_seek=max(0,min(media.get_duration(),base+offset))
                cancel('seek')
                timers['seek']=GLib.timeout_add(100,perform_seek)
            else:return False
            return True
        click=Gtk.GestureClick(button=1)
        def tapped(_,n,x,y):
            cancel('click')
            if n==2:fullscreen();return
            def toggle():
                timers['click']=0
                keys(None,Gdk.KEY_space,0,0)
                return False
            if n==1:timers['click']=GLib.timeout_add(Gtk.Settings.get_default().get_property('gtk-double-click-time'),toggle)
        click.connect('released',tapped)
        video.add_controller(click)
        ctrl=Gtk.EventControllerKey()
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.connect('key-pressed',keys);dialog.add_controller(ctrl)
        def stop(*_):
            if self.player==dialog:
                self.player=None
                cancel('click');cancel('hide');cancel('seek')
                media.pause()
                controls.set_media_stream(None)
                video.set_paintable(None)
                source.close()
                media.clear()
            return False
        dialog.connect('close-request',stop)
        dialog.connect('unrealize',stop)
        dialog.present();media.play()
        return dialog

    def preview(self,row):
        mime=row['mimeType']
        if mime.startswith('video/'):return self.play_video(row)
        if readable(row):
            if not hasattr(self.app,'reader_module'):
                import importlib.util
                if 'dinuu_reader' not in sys.modules:
                    spec=importlib.util.spec_from_file_location('dinuu_reader',Path(__file__).with_name('reader.py'))
                    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                    sys.modules['dinuu_reader']=module
                reader=sys.modules['dinuu_reader']
            else:reader=self.app.reader_module()
            pdf=mime=='application/pdf' or row['name'].lower().endswith('.pdf')
            return reader.Viewer(self,self.app,row['name'],pdf,row=row,drive=(Drive,BASE,file_id))
        text=mime.startswith('text/') or mime in ('application/json','application/xml')
        limit=256*1024
        def show(data=None):
            dialog=Gtk.Window(transient_for=self,modal=True,title='Drive preview',default_width=600)
            body=self.app.pad(self.app.box(True,12),16);dialog.set_child(body)
            body.append(self.app.label(row['name'],'accent'))
            if data is not None:
                view=Gtk.TextView(editable=False,monospace=True,wrap_mode=Gtk.WrapMode.WORD_CHAR)
                view.get_buffer().set_text(data.decode('utf-8',errors='replace').replace(chr(0),'�'))
                sc=Gtk.ScrolledWindow(min_content_height=320,vexpand=True);sc.set_child(view);body.append(sc)
            else:
                body.append(self.app.icon('text-x-generic',72))
                body.append(self.app.label('Download this file or open it online to view it.'))
            meta=GLib.format_size(int(row['size'])) if 'size' in row else 'Google Drive'
            body.append(self.app.label(meta+'   ·   '+row.get('modifiedTime','')[:10],'muted'))
            actions=self.app.box(gap=6);body.append(actions)
            def run(fn):
                dialog.destroy();fn()
            actions.append(self.app.button('Download',lambda:run(lambda:self.download_dialog([row])),'folder-download','primary'))
            actions.append(self.app.tool('document-properties','Properties',lambda:self.properties(row,dialog)))
            actions.append(self.app.button('Copy link',lambda:self.get_clipboard().set(self.link(row)),'edit-copy','flat'))
            actions.append(self.app.button('Open online',lambda:run(lambda:self.web(row)),'web-browser','flat'))
            actions.append(self.app.button('Close',dialog.destroy,'window-close','flat'))
            self.say('Preview · '+row['name'])
            dialog.present()
        if text and int(row.get('size',limit+1))<=limit:
            def fetch():
                return self.client.call('GET',BASE+'files/'+file_id(row),
                    params={'alt':'media','supportsAllDrives':'true'},preview_limit=limit)
            self.work(fetch,show,'Loading preview…')
        else:show()

    def link(self,row):
        return 'https://drive.google.com/open?id='+file_id(row)

    def web(self,row=None):
        if row is None:
            rows=self.selected()
            if not rows:return
            row=rows[0]
        uri=self.link(row)
        self.launch_external(lambda:Gio.AppInfo.launch_default_for_uri(uri,None),
                             'Opened in browser')

    def name_dialog(self,row):
        if self.busy or self.view=='Trash' or not (row or self.writable()):return
        parent=self.parent_id
        def apply(name):
            safe_name(name)
            fn=(lambda:self.client.update(row,{'name':name})) if row else (lambda:self.client.mkdir(parent,name))
            self.work(fn,lambda _:self.refresh('Saved in Google Drive'),'Saving…')
        self.app.Dinuu.ask(self,'Rename' if row else 'New folder',self.title_line.get_text(),
                           'Save',apply,row['name'] if row else 'New folder')

    def rename(self):
        if len(self.selected())==1:self.name_dialog(self.selected()[0])

    def change(self,rows,changes):
        if not rows:return
        def apply():
            for row in rows:self.client.update(row,changes)
        self.work(apply,lambda _:self.refresh('Updated in Google Drive'),'Updating Google Drive…')

    def star(self):
        rows=self.selected()
        self.change(rows,{'starred':not all(r.get('starred') for r in rows)})

    def trash(self):
        rows=self.selected()
        if not rows or self.view=='Trash' or self.busy:return
        self.app.Dinuu.ask(self,'Move to Google Drive Trash?',
            f'{len(rows)} selected · {self.identity.get_text() or self.switcher.get_selected_item().get_string()}\n'+
            '\n'.join(r['name'] for r in rows[:4])+'\nThis change applies to all connected devices.',
            'Move to Drive Trash',lambda:self.change(rows,{'trashed':True}))

    def restore(self):
        if self.view=='Trash':self.change(self.selected(),{'trashed':False})

    def pause(self,_):
        if self.resume.is_set():
            self.resume.clear();self.pause_btn.set_label('Resume');self.say('Pausing after the current chunk…')
        else:
            self.resume.set();self.pause_btn.set_label('Pause');self.say('Resuming…')

    def cancel(self):
        self.cancelled=True;self.resume.set();self.say('Stopping after the current request…')

    def report(self,msg):
        self.resume.wait()
        if self.cancelled:raise ValueError('Transfer stopped')
        GLib.idle_add(self.say,msg)

    def offer_upload(self,paths):
        if self.busy and not self.writing and self.empty.get_visible() and self.empty.get_text()=='Loading…':
            self.pending_upload=paths;return
        if self.busy:
            self.say('Wait for Google Drive, then retry the upload.');return
        if not self.client:
            self.say('Connect a Google account and enable Files first.');return
        dest=self.parent_id if self.writable() else 'root'
        title=self.title_line.get_text() if dest!='root' else 'My Drive'
        account=self.identity.get_text() or self.switcher.get_selected_item().get_string()
        def send():
            if self.busy:raise ValueError('Wait for Drive to finish refreshing.')
            self.upload(paths,dest)
        self.app.Dinuu.ask(self,'Upload to Google Drive?',
            f'{account} · {title}\n{len(paths)} selected. Folders include hidden files.\n'+
            '\n'.join(p.name for p in paths[:4]),'Upload',send)

    def upload(self,paths,dest=None):
        if self.busy or (not dest and not self.writable()) or not paths:
            self.say('Open a writable Drive folder first.');return False
        parent=dest or self.parent_id
        def run():
            for path in paths:self.client.upload(path,parent,self.report,self.app.validate)
        self.work(run,lambda _:self.refresh('Upload complete'),'Uploading…',True)
        return True

    def drop(self,_,data,x,y):
        paths=[f.get_path() for f in data.get_files()]
        return bool(paths and all(paths) and self.upload([Path(p) for p in paths]))

    def paste(self):
        if self.host.cut:self.say('Use Copy instead of Cut for uploads.');return
        if self.host.clip and self.writable():self.upload(list(self.host.clip))
        else:self.say('Copy local files in Dinuu first.')

    def copy(self):
        if self.busy or self.view=='Trash' or not self.selected():return
        self.host.clip=[];self.host.cut=False
        self.host.drive_clip=(self.client,self.selected())
        self.host.clip_status();self.host.preview()
        self.say('In a local Dinuu folder press Ctrl+V to download.')

    def choose(self,folders):
        dlg=Gtk.FileDialog(title='Upload to Google Drive',modal=True)
        def picked(dialog,result):
            try:
                items=dialog.select_multiple_folders_finish(result) if folders else dialog.open_multiple_finish(result)
                paths=[item.get_path() for item in items]
                if not all(paths):self.say('Choose local items.');return
                self.upload([Path(p) for p in paths])
            except GLib.Error:pass
        if folders:dlg.select_multiple_folders(self,None,picked)
        else:dlg.open_multiple(self,None,picked)

    def download_selected(self):
        rows=self.selected()
        if rows and all(map(media_item,rows)):
            return self.quick_download(rows)
        if rows:self.download_dialog(rows)

    def quick_download(self,rows,finished=None):
        if not rows or not self.client or self.closed or self.busy:
            if not self.closed:self.say('Wait for the current request, then retry.')
            if finished:finished(False)
            return
        if any(not media_item(r) or not r.get('capabilities',{}).get('canDownload',True) for r in rows):
            self.say('Download unavailable or restricted by the owner.')
            if finished:finished(False)
            return
        self.download(self.client,rows,Path.home()/'Downloads',quick=True,finished=finished)

    def download_dialog(self,rows=None):
        rows=rows or self.selected()
        dlg=Gtk.FileDialog(title='Download to local folder',modal=True)
        def picked(dialog,result):
            try:target=dialog.select_folder_finish(result).get_path()
            except GLib.Error:return
            if target:self.download(self.client,rows,Path(target))
        dlg.select_folder(self,None,picked)

    def download(self,client,rows,target,*,quick=False,finished=None):
        if self.busy:self.say('Wait for the current request.');return False
        if not rows or not isinstance(target,Path) or self.app.phone_label(target):return False
        def run():
            if quick and not target.exists():
                target.mkdir(mode=0o700,exist_ok=True)
            if not self.app.mounted(target) or not target.is_dir() or target.resolve()!=target:
                raise ValueError('Choose an available local folder.')
            for row in rows:
                if quick:
                    # Keep the Drive metadata unchanged when a local name is taken.
                    name=self.app.unique_name(target/safe_name(row['name'])).name
                    row=dict(row,name=name)
                client.download(row,target,self.report)
        def done(_):
            for tab in self.host.tabs:
                for pane in tab:
                    if pane.place==target:pane.load()
            self.say('Download complete · '+str(target));self.host.tell('Drive download complete')
            if finished:finished(True)
        self.work(run,done,'Downloading…',True,on_error=lambda:finished(False) if finished else None)
        return True

    def key(self,controller,key,code,mods):
        ctrl=mods&Gdk.ModifierType.CONTROL_MASK
        alt=mods&Gdk.ModifierType.ALT_MASK
        k=Gdk.keyval_to_lower(key)
        if ctrl and k in (Gdk.KEY_plus,Gdk.KEY_equal,Gdk.KEY_KP_Add):self.zoom(1);return True
        if ctrl and k in (Gdk.KEY_minus,Gdk.KEY_KP_Subtract):self.zoom(-1);return True
        if ctrl and k in (Gdk.KEY_0,Gdk.KEY_KP_0):self.zoom(0);return True
        if ctrl and k in (Gdk.KEY_1,Gdk.KEY_2):
            if self.grid!=(k==Gdk.KEY_1):self.swap_view()
            return True
        if ctrl and mods&Gdk.ModifierType.SHIFT_MASK and k==Gdk.KEY_f:self.overview(True);return True
        if ctrl and k==Gdk.KEY_f:self.show_search();return True
        if k==Gdk.KEY_Escape:
            self.close_search();self.selection.unselect_all();self.list.grab_focus();return True
        if self.busy:return False
        if ctrl and k in (Gdk.KEY_Tab,Gdk.KEY_ISO_Left_Tab) and self.users:
            step=-1 if mods&Gdk.ModifierType.SHIFT_MASK else 1
            self.switcher.set_selected((self.switcher.get_selected()+step)%len(self.users))
            return True
        if ctrl and mods&Gdk.ModifierType.SHIFT_MASK and k==Gdk.KEY_n:
            self.name_dialog(None);return True
        if alt and k in (Gdk.KEY_Return,Gdk.KEY_KP_Enter):self.properties();return True
        if alt and k in (Gdk.KEY_Left,Gdk.KEY_Up):self.back();return True
        if alt and k==Gdk.KEY_Right:self.forward();return True
        if isinstance(self.get_focus(),(Gtk.Text,Gtk.Entry,Gtk.TextView)):return False
        ch=Gdk.keyval_to_unicode(key)
        if not (ctrl or alt or mods&Gdk.ModifierType.SUPER_MASK) and ch and chr(ch).isprintable() and not chr(ch).isspace():
            self.show_search();self.search.set_text(chr(ch));self.search.set_position(-1);return True
        if k==Gdk.KEY_space and not ctrl and self.view!='Trash' and len(self.selected())==1 and readable(self.selected()[0]):
            self.preview(self.selected()[0]);return True
        if ctrl and k==Gdk.KEY_c:self.copy()
        elif ctrl and k==Gdk.KEY_v:self.paste()
        elif ctrl and k==Gdk.KEY_a:self.selection.select_all()
        elif k==Gdk.KEY_F5:self.refresh()
        elif k==Gdk.KEY_F2:self.rename()
        elif k==Gdk.KEY_Delete:self.trash()
        elif k==Gdk.KEY_BackSpace:self.back()
        else:return False
        return True

    def closing(self,*_):
        if self.busy:
            self.say('Wait for the current request or stop the transfer.');return True
        if self.player:self.player.close()
        if self.filter_timer:GLib.source_remove(self.filter_timer)
        if self.zoom_tick:self.remove_tick_callback(self.zoom_tick)
        self.closed=True;GLib.source_remove(self.timer);GLib.source_remove(self.sweep_timer)
        if self.thumb_timer:GLib.source_remove(self.thumb_timer)
        self.thumb_pool.shutdown(wait=False,cancel_futures=True)
        self.snapshots.clear()
        self.cache.clear();self.retry.clear()
        if self.client:self.client.session.close()
        if hasattr(self,'layout_handler') and self.get_surface():
            self.get_surface().disconnect(self.layout_handler)
        self.host.drive_window=None;self.host.drive_clip=None
        self.host.clip_status();self.host.preview()
        return False

class PlayerHost:
    properties=DriveWindow.properties
    play=DriveWindow._player_window

    def __init__(self,app,ui,payload):
        self.app=ui
        self.application=app
        self.client=Drive(payload['account'])
        self.player=None
        self.title_line=Gtk.Label(label=payload['view'])

    def get_application(self):return self.application

    def say(self,message):
        print('Dinuu: unable to open video stream',file=sys.stderr)

    def request_download(self):
        self.download_button.set_sensitive(False)
        self.download_button.get_child().get_last_child().set_text('Downloading…')
        try:os.write(1,b'D')
        except OSError:self.download_button.get_child().get_last_child().set_text('Drive unavailable')

    def command(self,fd,condition):
        if not self.player:return False
        command=os.read(fd,128) if condition&GLib.IO_IN else b""
        if not command:
            self.player.close()
            return False
        if b'P' in command:self.player.present()
        if b'S' in command or b'E' in command:
            self.download_button.set_sensitive(True)
            self.download_button.get_child().get_last_child().set_text(
                'Saved to Downloads' if b'S' in command else 'Retry download')
        return True

def player_main():
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import dinuu
    payload=json.loads(sys.stdin.buffer.readline())
    app=Gtk.Application(application_id='local.dinuu.Player',flags=Gio.ApplicationFlags.NON_UNIQUE)
    GLib.set_application_name('Dinuu Video')
    started=[]
    def activate(app):
        Gtk.Settings.get_default().set_property('gtk-application-prefer-dark-theme',True)
        css=Gtk.CssProvider();css.load_from_data(dinuu.BASE_CSS.encode())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,800)
        host=PlayerHost(app,dinuu,payload)
        player=host.play(payload['row'],muted=payload['muted'])
        if not player:return
        started.append(True)
        GLib.io_add_watch(0,GLib.PRIORITY_DEFAULT,GLib.IO_IN|GLib.IO_HUP|GLib.IO_ERR,host.command)
        def ready(media,*_):
            if not host.player:return
            if media.get_timestamp()>0 and media.has_video():
                media.disconnect(ready_handler)
                try:os.write(1,b'R')
                except OSError:player.close()
        ready_handler=player.media.connect('notify::timestamp',ready)
    app.connect('activate',activate)
    result=app.run([sys.argv[0]])
    return result if started else 1

if __name__=='__main__' and sys.argv[1:]==['--player']:
    sys.exit(player_main())
