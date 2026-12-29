#!/usr/bin/python3 -I
"""Dinuu — standalone desktop file manager."""
import json, itertools, queue, concurrent.futures
import os, sys, time, shutil, stat, threading, subprocess, mimetypes, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, unquote
import gi
gi.require_version('Gtk','4.0')
gi.require_version('Gdk','4.0')
gi.require_version('GdkPixbuf','2.0')
from gi.repository import Gtk, Gdk, Gio, GLib, GdkPixbuf, Pango

HOME=Path.home()
PROJECT=HOME/'Projects'
ARCH=HOME/'Documents'
DL=HOME/'Downloads'
DRIVES=[('Filesystem',Path('/'))]
QUICK=[
('Projects',PROJECT,'#398bff','M39 34L29 43 39 52 M61 34L71 43 61 52 M54 29L46 56'),
('Documents',ARCH,'#a072f2','M27 39L50 29 73 39 50 49Z M36 44V52Q50 61 64 52V44 M72 40V52'),
('Videos',HOME/'Videos','#f65c70','M30 30H70V56H30Z M38 30V56 M62 30V56 M46 37L55 43 46 49Z'),
('Music',HOME/'Music','#efa12c','M31 39V47 M39 34V52 M47 28V58 M55 35V51 M63 31V55 M71 40V46'),
('Pictures',HOME/'Pictures','#12bfaf','M31 30H69V56H31Z M32 52L44 41 52 49 59 43 68 53 M57 36a2 2 0 1 0 4 0a2 2 0 1 0 -4 0'),
('Downloads',DL,'#44bf6b','M50 27a16 16 0 1 0 0 32a16 16 0 1 0 0 -32 M42 43L48 49 59 37')]
CSS="""
window, .main {background:#1c1c20;color:#f5f5f7;}
headerbar {background:#26262b;color:white; border-bottom:1px solid #39393e;box-shadow:none;}
button {color:#f2f2f4;background:#343439;border:0;box-shadow:none;text-shadow:none;border-radius:8px;padding:7px 12px;}
button:hover {background:#46464e;}
button:disabled {opacity:.45;}
.flat, .place, .tile, .drive {background:transparent;}
.place {padding:9px 11px;}
.active {background:#573421;color:#ffbc88;}
.side {background:#252529;border-right:1px solid #38383e;}
.title1 {font-size:23px;font-weight:800;}
.title2 {font-size:16px;font-weight:700;}
.muted {color:#b4b3be;font-size:12px;}
.cap {font-weight:700;font-size:11px;letter-spacing:1px;color:#acaab6;}
.tile {padding:6px 1px;font-weight:500;}
.drive {padding:10px;background:#27272c;}
.drive:hover,.tile:hover,.flat:hover,.place:hover {background:#3b3b42;}
.panel {background:#242428;border:1px solid #39393e;border-radius:14px;}
list, row {background:transparent;color:#ececf1;}
row {border-radius:7px;padding:8px 9px;}
row:hover {background:rgba(255,255,255,0.08);}
row:selected {background:rgba(172,126,255,0.28);color:white;}
.primary {background:#c94d10;color:white;font-weight:700;}
.primary:hover {background:#e65f1d;}
entry {background:#303035;color:white;box-shadow:none;border:1px solid #48484e;border-radius:9px;padding:5px 10px;caret-color:white;}
separator {background:#39393f;min-height:1px;}
progressbar trough, progressbar progress {border:0;min-width:4px;margin:0;min-height:6px;border-radius:6px;background:#494951;}
progressbar progress {background:#40c6b7;}
.amber progress {background:#f4ac50;}
.purple progress {background:#b084ed;}
.blue progress {background:#5c9df5;}
"""
def box(vertical=False,gap=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,spacing=gap)
def pad(w,n):
    for d in ['top','bottom','start','end']:getattr(w,'set_margin_'+d)(n)
    return w
def label(text,css='',expand=False):
    w=Gtk.Label(label=text,xalign=0,hexpand=expand)
    if css:w.add_css_class(css)
    w.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    return w
def icon(name,size=18):
    i=Gtk.Image.new_from_icon_name(name+'-symbolic');i.set_pixel_size(size);return i
def button(text,fn,img='',css=''):
    b=Gtk.Button();line=box(gap=8)
    if img:line.append(icon(img,17))
    if text:line.append(label(text))
    b.set_child(line)
    if css:b.add_css_class(css)
    b.connect('clicked',lambda *_:fn())
    return b
def clear(w):
    while w.get_first_child():w.remove(w.get_first_child())
def folder(color,glyph):
    svg=f'''<svg xmlns="http://www.w3.org/2000/svg" width="100" height="76"><defs>
    <linearGradient id="a" x2="0" y2="1"><stop stop-color="{color}"/><stop offset="1" stop-color="{color}" stop-opacity=".72"/></linearGradient>
    </defs><path fill="{color}" d="M5 16Q5 6 15 6H38L50 15H85Q95 15 95 25V58H5Z"/>
    <path fill="#fff" opacity=".5" d="M10 15H37L46 19H88V29H10Z"/>
    <rect fill="#252529" x="4" y="19" width="92" height="52" rx="9"/>
    <rect fill="url(#a)" x="4" y="19" width="92" height="52" rx="9" stroke="#fff" stroke-opacity=".22"/>
    <path stroke="white" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round" d="{glyph}" fill="none"/></svg>'''
    loader=GdkPixbuf.PixbufLoader.new_with_type('svg');loader.write(svg.encode());loader.close()
    return Gtk.Image.new_from_paintable(Gdk.Texture.new_for_pixbuf(loader.get_pixbuf()))
def size(n):return GLib.format_size(n)
PHONES=('Phone 1','Phone 2')
PHONE_ROOTS={}
PHONE_SHARES={}
PHONE_PARTIAL=set()
# Only short-lived directory metadata is cached. Never persist phone content.
PHONE_PAGES={}
PHONE_MOUNTS={}
TRANSFERS=threading.Event()

def sshfs_mount_id(root):
    # Reading the kernel mount table avoids waking a sleeping phone just to
    # display the names of its shares. Validate the actual path on traversal.
    try:
        with open('/proc/self/mountinfo') as mounts:
            for line in mounts:
                if ' - fuse.sshfs ' in line:
                    fields=line.split()
                    if fields[4]==str(root):return fields[0]
    except OSError:pass
    return None

def phone_name(path):
    for name,root in PHONE_ROOTS.items():
        if path==root:return name
        if path in PHONE_SHARES.get(root,{}):return PHONE_SHARES[root][path]
    return path.name or '/'

def phone_label(path):
    if isinstance(path,Path):
        return next((name for name,root in PHONE_ROOTS.items() if path.is_relative_to(root)),None)

def kde_call(method,device=None,params=None,timeout=5000):
    service='org.kde.kdeconnect'
    path='/modules/kdeconnect'
    interface=service+'.daemon'
    if device is not None:
        if not device or not device.isascii() or not device.replace('_','').isalnum():
            raise ValueError('Invalid KDE Connect device ID')
        path+='/devices/'+device+'/sftp'
        interface=service+'.device.sftp'
    try:
        bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
        reply=bus.call_sync(service,path,interface,method,params,None,Gio.DBusCallFlags.NONE,timeout,None)
    except GLib.Error as err:
        if device:raise RuntimeError('Phone storage unavailable. Check Filesystem expose on Android and the SFTP plugin on Ubuntu, then retry.') from err
        raise RuntimeError('Open KDE Connect on Ubuntu and try again.') from err
    values=reply.unpack()
    return values[0] if values else None

def pairing_hint():
    try:
        import ipaddress
        routes=json.loads(subprocess.check_output(['ip','-j','-4','route','show','default'],timeout=2))
        source=next(r['prefsrc'] for r in routes if r.get('prefsrc') and r.get('dev','').startswith(('en','eth','wl')))
        if ipaddress.ip_address(source).is_private:
            return 'No PC listed? On Android tap ⋮ → Add devices by IP → '+source
    except (StopIteration,ValueError,OSError,subprocess.SubprocessError):pass
    return 'No PC listed? On Android use ⋮ → Add devices by IP with the PC’s local IP.'

def available_phones():
    return kde_call('deviceNames',params=GLib.Variant('(bb)',(True,True)))

discovery_lock=threading.Lock()
next_discovery=0

def discover_phones():
    global next_discovery
    with discovery_lock:
        if time.monotonic()<next_discovery:return
        next_discovery=time.monotonic()+45
    try:subprocess.run(['kdeconnect-cli','--refresh'],timeout=5,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except (OSError,subprocess.TimeoutExpired):pass

def check_phone(device,root,recover):
    if device not in available_phones():
        discover_phones()
        raise RuntimeError('Phone offline')
    current=sshfs_mount_id(root)
    if not recover and current and current==PHONE_MOUNTS.get(root) and kde_call('isMounted',device):
        return current
    if connect_storage(device)!=root:raise RuntimeError('Storage path changed. Reopen the phone')
    return PHONE_MOUNTS[root]

def connect_storage(device):
    if device not in available_phones():raise RuntimeError('Phone offline. Open KDE Connect on your phone and refresh.')
    if not kde_call('isMounted',device):
        kde_call('mountAndWait',device,timeout=35000)
    if not kde_call('isMounted',device):
        error=kde_call('getMountError',device)
        raise RuntimeError((error or 'Phone unavailable')+' · Grant folder access in KDE Connect, then refresh.')
    raw=kde_call('mountPoint',device)
    if not raw or not isinstance(raw,str):raise RuntimeError('No phone storage location returned.')
    root=Path(raw)
    if not root.is_absolute() or root==Path('/') or '..' in root.parts:
        raise RuntimeError('Invalid phone mount path.')
    mount_id=None
    for _ in range(25):
        mount_id=sshfs_mount_id(root)
        if mount_id or root.is_mount():break
        time.sleep(.12)
    if not mount_id and (root.resolve(strict=True)!=root or not root.is_mount()):
        raise RuntimeError('Phone share is not mounted. Reconnect in KDE Connect.')
    locations=kde_call('getDirectories',device) or {}
    shares={}
    for path,label in locations.items():
        folder=Path(path)
        if folder!=root and folder.is_relative_to(root) and '..' not in folder.parts:
            if mount_id or (folder.is_dir() and folder.resolve()==folder):shares[folder]=label
    if not shares or any(Path(k)==root for k in locations):
        shares={}
        with os.scandir(root) as entries:
            if next(entries,None) is None:raise RuntimeError('No shared folders yet. Add a storage location in Filesystem expose.')
    PHONE_MOUNTS[root]=mount_id
    PHONE_SHARES[root]=shares
    return root

def mounted(p):
    name=phone_label(p)
    if name:return PHONE_ROOTS[name].is_mount()
    return all(not p.is_relative_to(root) or root.is_mount() for _,root in DRIVES[1:])
def sensitive(p):
    s=p.name.lower()
    return s.startswith('.') or any(k in s for k in ['password','secret','credential','recovery-code','private-key','api-key','api_key','token']) or p.suffix.lower() in {'.pem','.key','.p12','.kdbx'}
def entry(p):
    try:
        st=p.lstat()
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):return None
        p.name.encode('utf8')
        return (p,stat.S_ISDIR(st.st_mode),st.st_size,st.st_mtime)
    except (OSError,UnicodeError):return None
# Reuse immutable directory entries on back/forward. Re-read the directory
# and stat each entry so renames, replacements and size changes stay visible.
@lru_cache(maxsize=8192)
def local_entry(parent,name,directory,size,mtime):
    return (parent/name,directory,size,mtime)

def read_page(place,hidden=False,cancel=None):
    if place=="Trash":return trash_entries()
    if isinstance(place,Path):
        phone=phone_label(place)
        root=PHONE_ROOTS.get(phone)
        mount_id=PHONE_MOUNTS.get(root)
        if mount_id:
            if sshfs_mount_id(root)!=mount_id:raise OSError('Phone disconnected. Waiting for reconnect…')
            if PHONE_SHARES.get(place):
                return [(path,True,0,0) for path in PHONE_SHARES[place]]
            if place.resolve(strict=True)!=place:raise OSError('Phone folder unavailable')
        elif not mounted(place):raise OSError('Drive is not mounted')
        if PHONE_SHARES.get(place):
            return [e for path in PHONE_SHARES[place] if (e:=entry(path))]
        items=[]
        try:
            with os.scandir(place) as entries:
                for f in entries:
                    if cancel and cancel.is_set():return []
                    if not hidden and f.name.startswith('.'):continue
                    try:
                        st=f.stat(follow_symlinks=False)
                        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):continue
                        f.name.encode('utf8')
                        directory=stat.S_ISDIR(st.st_mode)
                        if phone:items.append((Path(f.path),directory,st.st_size,st.st_mtime))
                        else:items.append(local_entry(place,f.name,directory,st.st_size,st.st_mtime))
                    except (OSError,UnicodeError):continue
            PHONE_PARTIAL.discard(place)
        except OSError as err:
            # Some Android SFTP providers reject listing the storage root
            # while allowing traversal of its public subdirectories.
            if err.errno not in (5,13) or not any(place in shares for shares in PHONE_SHARES.values()):raise
            known={e[0] for e in items}
            for child in ('DCIM','Download','Documents','Pictures','Movies','Music','Podcasts','Recordings',
                          'Audiobooks','Bluetooth','WhatsApp','Android','Notifications','Ringtones','Alarms'):
                path=place/child
                if path not in known and (e:=entry(path)) and e[1]:items.append(e)
            if not items:raise
            PHONE_PARTIAL.add(place)
        return items
    found={}
    if place=='Workspace':
        import xml.etree.ElementTree as ET
        try:
            tree=ET.parse(HOME/'.local/share/recently-used.xbel')
            for el in tree.findall('bookmark')[-200:]:
                u=urlsplit(el.get('href',''))
                if u.scheme=='file' and not u.netloc:
                    p=Path(unquote(u.path))
                    if not any(p.is_relative_to(d) for d in [HOME,ARCH]) or any(i.startswith('.') for i in p.parts) or sensitive(p):continue
                    e=entry(p)
                    if e and not e[1]:found[p]=e
        except (OSError,ET.ParseError):pass
    for root in (DL,HOME/'Screenshots',HOME/'Videos',HOME/'Documents'):
        try:
            with os.scandir(root) as entries:
                for item in entries:
                    if cancel and cancel.is_set():return []
                    try:
                        if not item.is_file(follow_symlinks=False):continue
                        p=Path(item.path)
                        if sensitive(p):continue
                        item.name.encode('utf8')
                        st=item.stat(follow_symlinks=False)
                        found[p]=(p,False,st.st_size,st.st_mtime)
                    except (OSError,UnicodeError):continue
        except OSError:pass
    if place=='Workspace':
        from heapq import nlargest
        return nlargest(100,found.values(),key=lambda x:x[3])
    values=sorted(found.values(),key=lambda x:-x[3])
    if place=='This week':return [e for e in values if time.time()-e[3]<7*86400]
    return values[:100]

SCAN_VIEWS=('Large files','Duplicates')
SCAN_LIMIT=50_000_000
SCAN_LOCK=threading.Lock()
SCAN_SKIP={'node_modules','__pycache__','venv','Temporary-Production','Test-Renders',
           '$RECYCLE.BIN','System Volume Information','lost+found','snap','__MACOSX',
           'render_frames','generated_frames','frame-sequences','frames','temp_frames'}

def scan_roots():
    # Restrict traversal to personal storage, never /proc, /sys or system folders.
    roots=[HOME]
    for _,path in DRIVES[1:]:
        if path.is_mount() and not path.is_symlink():roots.append(path)
    return roots

def scan_storage(place,roots,cancel,out):
    """Read-only scan. Only this worker touches the size and content indexes."""
    import hashlib
    from collections import deque
    class Cancelled(Exception):pass
    def check():
        if cancel.is_set():raise Cancelled
    def identity(st):
        return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns
    def open_checked(item):
        path,key=item
        with_fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        f=os.fdopen(with_fd,'rb')
        if identity(os.fstat(f.fileno()))!=key:
            f.close();raise OSError('File changed')
        return f
    def signature(item):
        # Only hash a sample to narrow candidates. Confirm every byte below.
        with open_checked(item) as f:
            data=f.read(8192)
            if item[1][2]>8192:
                f.seek(max(8192,item[1][2]-8192));data+=f.read(8192)
            return hashlib.blake2b(data,digest_size=16).digest()
    def identical(a,b):
        with open_checked(a) as f,open_checked(b) as g:
            remaining=a[1][2]
            while remaining:
                check()
                n=min(remaining,512*1024)
                buf=f.read(n)
                if len(buf)!=n or buf!=g.read(n):return False
                remaining-=n
                publish()
            return identity(os.stat(a[0],follow_symlinks=False))==a[1] and identity(os.stat(b[0],follow_symlinks=False))==b[1]
    checked=skipped=groups=0
    pending=[];last=time.monotonic();location='Waiting'
    def publish(final=None):
        nonlocal pending,last
        if final is None and len(pending)<128 and time.monotonic()-last<.14:return
        while True:
            check()
            try:
                out.put((pending,checked,skipped,groups,location,final),timeout=.1)
                break
            except queue.Full:continue
        pending=[];last=time.monotonic()
    def emit(item,group):
        p,key=item
        pending.append(((p,False,key[2],key[3]/1e9),group))
    sizes={};linked=set()
    def match(item):
        nonlocal groups,skipped
        length=item[1][2]
        prev=sizes.get(length)
        if prev is None:
            sizes[length]=item;return
        if isinstance(prev,tuple):
            table=sizes[length]={}
            try:table[signature(prev)]=[[prev,0]]
            except OSError:skipped+=1
        else:table=prev
        candidates=table.setdefault(signature(item),[])
        for pair in candidates:
            check()
            first,gid=pair
            if first[1][:2]==item[1][:2]:return
            try:same=identical(first,item)
            except OSError:
                skipped+=1;continue
            if same:
                if not gid:
                    groups+=1;gid=pair[1]=groups;emit(first,gid)
                emit(item,gid);return
        candidates.append([item,0])
    acquired=False
    try:
        while not acquired:
            check();acquired=SCAN_LOCK.acquire(timeout=.15);publish()
        todo=deque();devices=set()
        for root in roots:
            try:
                info=root.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_dev in devices:continue
                devices.add(info.st_dev)
                todo.append((root,info.st_dev,root.name))
            except OSError:skipped+=1
        while todo:
            check()
            folder,dev,location=todo.popleft()
            try:
                info=folder.lstat()
                if info.st_dev!=dev or not stat.S_ISDIR(info.st_mode):continue
                with os.scandir(folder) as children:
                    for d in children:
                        check();publish()
                        if d.name.startswith('.') or d.name in SCAN_SKIP:continue
                        try:
                            d.name.encode('utf8')
                            path=Path(d.path)
                            if sensitive(path) or d.is_symlink():continue
                            if d.is_dir(follow_symlinks=False):
                                if d.name.startswith('lab.') and folder.name.startswith('dinuu-v') and (path/'weston.log').is_file():continue
                                if path not in roots:todo.append((path,dev,location))
                                continue
                            if not d.is_file(follow_symlinks=False):continue
                            st=d.stat(follow_symlinks=False)
                            if st.st_dev!=dev or not stat.S_ISREG(st.st_mode):continue
                            checked+=1
                            if checked%512==0:cancel.wait(.004)
                            if st.st_nlink>1:
                                inode=dev,st.st_ino
                                if inode in linked:continue
                                linked.add(inode)
                            if place=='Large files':
                                if st.st_size>=SCAN_LIMIT:emit((path,identity(st)),0)
                            elif st.st_size:match((path,identity(st)))
                        except (OSError,UnicodeError):skipped+=1
            except OSError:skipped+=1
        publish('Complete')
    except Cancelled:pass
    except Exception as exc:
        try:publish('Error: '+str(exc))
        except Cancelled:pass
    finally:
        if acquired:SCAN_LOCK.release()


APPID="local.dinuu.Files"
ICON=Path(__file__).resolve().with_name("dinuu.svg")
CONFIG=HOME/'.config/dinuu/preferences.json'
pool=concurrent.futures.ThreadPoolExecutor(3,thread_name_prefix="dinuu")
TEST='--test' in sys.argv
BASE_CSS=CSS+"""
window {background:#17181f;}
headerbar {background:#21222b;min-height:36px;padding:0 6px;}
headerbar button, .toolbar button, .pane dropdown button {min-height:22px;padding:3px 8px;}
headerbar button.compact, .toolbar button.compact {min-height:20px;padding:4px 7px;}
.pathbar {background:rgba(255,255,255,.065);border-radius:8px;}
.pathbar button {padding:3px 6px;color:#c5c8d5;}
.pathbar button.current {font-weight:bold;color:white;}
.pathbar button:hover {background:rgba(255,255,255,.12);color:white;}
headerbar .pathbar {margin:3px 0;}
headerbar .pathbar entry {min-height:24px;margin:0;padding:3px 7px;}
headerbar button.compact, headerbar .pathbar button {margin:0 1px;padding:3px 5px;}
headerbar dropdown, headerbar dropdown button {margin:0;min-height:26px;padding:1px 4px;font-size:12px;}
headerbar .pathbar button, headerbar dropdown {margin:0;}
.footbar {padding:2px 4px;border-radius:8px;}
.footbar button.drive {padding:2px 6px;}
.footbar .drive label {font-size:11px;}
.notice {padding:6px 14px;border-radius:10px;background:#292b39;color:white;}
.pane entry {min-height:24px;padding:3px 9px;}
button.drive {padding:4px 8px;border-radius:7px;}
.drive progressbar trough, .drive progressbar progress {min-height:3px;}
button.tile {padding:3px 4px;}
.toolbar label {font-size:12px;}
.side {background:#20212a;border-right:1px solid #30323e;}
.active,.active:hover {background:rgba(255,255,255,0.13);color:#fff;}
.primary {background:#6953ce;}
.primary:hover {background:#7961df;}
.panel,.drive {background:#21222c;border:1px solid #343543;}
.tile:hover,.drive:hover {background:rgba(255,255,255,0.08);}
.muted {color:#b1b4ca;}
.cap {color:#9599b1;}
.accent {color:#b5a5ff;}
.green {color:#73dbc3;}
button.compact {padding:5px 7px;min-width:18px;min-height:18px;}
button.place {padding:5px 10px;}
.pane {border:1px solid transparent;border-radius:11px;}
.focuspane {border:1px solid #8f7de1;}
button.place.insert-before {box-shadow:inset 0 3px #bba5ff;}
button.place.insert-after {box-shadow:inset 0 -3px #bba5ff;}
.pin-drop {background:rgba(172,126,255,.15);border-radius:9px;box-shadow:inset 0 0 0 2px #bba5fa;}
.empty-mark {color:#c2c5da;opacity:0.9;}
.empty-mark label {font-weight:900;letter-spacing:-1px;}
.empty-mark image {opacity:0.60;}
.marquee {background:rgba(172,126,255,0.18);border:1px solid rgba(195,162,255,0.8);border-radius:4px;}
.format-tag {background:#315795;color:white;font-weight:700;font-size:10px;border-radius:4px;padding:2px 5px;}
.format-tag.paper {background:#b53543;}
.format-tag.media {background:#7849a6;}
.format-tag.code {background:#107265;}
.format-tag.package {background:#99530c;}
.pickmark {background:rgba(32,32,40,.90);border:1px solid rgba(255,255,255,.62);border-radius:6px;color:white;padding:2px;}
gridview .pickmark {opacity:0;}
gridview .filetile:hover .pickmark,gridview child:selected .pickmark {opacity:1;}
listview row:selected .pickmark,gridview child:selected .pickmark {background:#7458cc;border-color:#c6baff;}
listview,gridview {background:transparent;color:#ececf5;}
gridview.view > child, listview.view > row, listview row,gridview child,listview row:selected,gridview child:selected,
listview row:hover,gridview child:hover {padding:0;margin:0;background:transparent;outline:none;box-shadow:none;transition:none;}
.filetile {border-radius:9px;padding:3px 5px;transition:none;}
gridview child > .filetile {margin:0;min-width:84px;}
.filetile:hover {background:rgba(255,255,255,0.08);}
listview row:selected .filetile,gridview child:selected .filetile {background:rgba(172,126,255,0.28);color:#fff;}
listview row:selected .filetile:hover,gridview child:selected .filetile:hover {background:rgba(172,126,255,0.36);}
listview row:focus-visible .filetile,gridview child:focus-visible .filetile {box-shadow:inset 0 0 0 2px #bba5fa;}
button.place:hover {background:rgba(255,255,255,0.08);}
button.place.active,button.place.active:hover {background:rgba(172,126,255,.24);box-shadow:inset 3px 0 #bda8ff;}
popover contents {background:#2a2b36;color:white;}
.file-menu button {min-height:21px;padding:6px 10px;border-radius:6px;}
.file-menu separator {margin:4px 5px;}
.file-menu button.title2 {font-size:13px;}
.dim {background:#20212a;border-radius:8px;}
.mini {font-size:12px;font-weight:600;}
.mono {font-family:monospace;font-size:12px;}
"""
LIGHT_CSS="""
window, .main {background:#fcfcfe;color:#202331;}
headerbar, .toolbar, .side, .dim {background:#f1f3f9;color:#252a3a;}
headerbar, .side {border-color:#d8ddea;}
button {color:#282e40;background:#e6e9f2;}
.flat, .place, .tile {background:transparent;}
button:hover, .flat:hover, .place:hover, .tile:hover, .drive:hover,
button.place:hover, .filetile:hover, row:hover {background:#e2e6f0;}
.panel, .drive {background:#f6f7fb;border-color:#d9dfea;}
.pathbar {background:#e4e8f1;}
.pathbar button {color:#45506a;}
.pathbar button.current, .pathbar button:hover {color:#181d2e;}
.pathbar button:hover {background:#d5dbea;}
.muted, .cap {color:#535d74;}
.accent {color:#6953ce;}
.green {color:#096953;}
.empty-mark {color:#68748b;}
list, listview, gridview, row, popover contents {color:#252b3c;}
popover contents, entry, searchentry, textview, textview text {
    background:#ffffff;color:#202331;border-color:#cbd2e1;caret-color:#202331;}
entry placeholder, searchentry placeholder {color:#606b80;}
separator, progressbar trough {background:#d9deea;}
.active, .active:hover, button.place.active, button.place.active:hover,
row:selected, listview row:selected .filetile, gridview child:selected .filetile {
    background:alpha(#6953ce,.15);color:#1e2436;}
button.place.active, button.place.active:hover {box-shadow:inset 3px 0 #6953ce;}
listview row:selected .filetile:hover, gridview child:selected .filetile:hover {background:alpha(#6953ce,.23);}
.primary, .primary:hover {background:#6953ce;color:white;}
.primary:hover {background:shade(#6953ce,.9);}
"""
def read_settings():
    if not TEST:
        try:
            d=json.loads(CONFIG.read_text())
            if isinstance(d,dict):return d
        except (OSError,ValueError):pass
    return {}
transfer_pool=concurrent.futures.ThreadPoolExecutor(1,thread_name_prefix='transfers')
def async_task(fn,callback,executor=pool):
    def result(f):
        try:value,err=f.result(),None
        except Exception as ex:value,err=None,str(ex)
        def deliver():callback(value,err);return False
        GLib.idle_add(deliver)
    executor.submit(fn).add_done_callback(result)
def tool(sym,tip,fn):
    b=button('',fn,sym,'flat');b.add_css_class('compact');b.set_tooltip_text(tip);return b
def toggle(w,cls,state):
    (w.add_css_class if state else w.remove_css_class)(cls)
def basename(p):return phone_name(p) if isinstance(p,Path) else p
def unique_name(path):
    if not os.path.lexists(path):return path
    for n in itertools.count(1):
        p=path.with_name(f"{path.stem} (copy {n}){path.suffix}")
        if not os.path.lexists(p):return p
def validate(p):
    if any(p in shares for shares in PHONE_SHARES.values()):raise ValueError('Open the shared storage first and select its contents.')
    if not mounted(p) or not p.is_absolute() or p.resolve(strict=True)!=p or p.is_mount():
        raise ValueError('Links, offline locations and mount points cannot be modified.')
    if not entry(p):raise ValueError('Only regular files and folders are supported.')
def phone_delete_plan(name,root,parent,paths):
    """Capture exactly the selected children, including hidden descendants."""
    if not paths or PHONE_ROOTS.get(name)!=root or not root.is_mount():
        raise ValueError('Reconnect the phone first.')
    shares=PHONE_SHARES.get(root,{})
    if not any(parent.is_relative_to(s) for s in (shares or [root])):
        raise ValueError('Open a shared folder first.')
    if parent.resolve(strict=True)!=parent or parent in PHONE_PARTIAL and parent==root:
        raise ValueError('Open a regular shared folder first.')
    dev=root.stat().st_dev
    plan=[]
    def visit(p):
        st=p.lstat()
        if st.st_dev!=dev or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise ValueError('Links, mounts and special files cannot be deleted.')
        directory=stat.S_ISDIR(st.st_mode)
        if directory:
            with os.scandir(p) as stream:
                children=sorted(d.name for d in stream)
            for child in children:visit(p/child)
        plan.append((p,directory,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns))
    for path in paths:
        if path.parent!=parent or path==root or path in shares or path.name in ('','..','.'):
            raise ValueError('Storage roots cannot be deleted.')
        if any(s.is_relative_to(path) for s in shares):raise ValueError('Protected storage location.')
        validate(path)
        visit(path)
    return plan

def delete_from_phone(name,root,parent,paths,plan):
    if phone_delete_plan(name,root,parent,paths)!=plan:
        raise ValueError('Selection changed. Refresh the folder and try again.')
    count=0
    try:
        for p,directory,dev,ino,length,stamp in plan:
            if PHONE_ROOTS.get(name)!=root or p.parent.resolve(strict=True)!=p.parent:
                raise ValueError('Storage location changed.')
            st=p.lstat()
            if (dev,ino)!=(st.st_dev,st.st_ino) or stat.S_ISLNK(st.st_mode):
                raise ValueError('An item changed.')
            if directory:p.rmdir()
            else:
                if not stat.S_ISREG(st.st_mode) or (length,stamp)!=(st.st_size,st.st_mtime_ns):
                    raise ValueError('A file changed.')
                p.unlink()
            count+=1
    except (OSError,ValueError) as err:
        raise RuntimeError(f'{count} entries deleted. {err}') from err

def dest(parent,name):
    if not name.strip() or name in ('.','..') or '/' in name or '\0' in name:
        raise ValueError('Enter a single valid name.')
    if parent.resolve(strict=True)!=parent or not mounted(parent):raise ValueError('Folder unavailable')
    return parent/name
def zip_members(archive):
    entries=archive.infolist()
    if len(entries)>100000:raise ValueError('ZIP contains over 100,000 entries.')
    for info in entries:
        name=info.filename.replace('\\','/')
        parts=name.rstrip('/').split('/')
        kind=stat.S_IFMT(info.external_attr>>16)
        if (info.orig_filename!=info.filename or name.startswith('/') or ':' in parts[0]
                or any(part in ('','.','..') for part in parts)
                or kind not in (0,stat.S_IFREG,stat.S_IFDIR)):
            raise ValueError('Unsafe path or link in ZIP. Extraction stopped.')
        yield info,Path(*parts)

def inspect_zip(paths):
    from zipfile import ZipFile
    count=total=0;encrypted=False;names=[]
    for path in paths:
        validate(path)
        with ZipFile(path) as archive:
            for info,rel in zip_members(archive):
                count+=1;total+=info.file_size
                encrypted|=bool(info.flag_bits & 1)
                if len(names)<50:names.append(str(rel)+('/' if info.is_dir() else ''))
    return count,total,encrypted,names

def extract_zip(path,parent,report,password=None):
    from zipfile import ZipFile
    from tempfile import TemporaryDirectory
    validate(path)
    stem=path.stem if path.stem not in ('','.','..') else 'Archive'
    target=dest(parent,stem)
    if phone_label(parent):raise ValueError('Choose a local extraction folder.')
    with ZipFile(path) as archive:
        total=sum(i.file_size for i,_ in zip_members(archive))
        if total+16*1024**2>shutil.disk_usage(parent).free:
            raise ValueError('Not enough free space to extract this ZIP.')
        # Publish only after every file passes decompression and CRC checks.
        with TemporaryDirectory(dir=parent,prefix='.dinuu-unzip-') as tmp:
            stage=Path(tmp)/'contents';stage.mkdir()
            done=0
            for info,rel in zip_members(archive):
                item=stage/rel
                if info.is_dir():
                    item.mkdir(parents=True,exist_ok=True);continue
                item.parent.mkdir(parents=True,exist_ok=True)
                with archive.open(info,pwd=password) as src,item.open('xb') as out:
                    while chunk:=src.read(1024*1024):
                        out.write(chunk);done+=len(chunk)
                        report(done,total)
            for n in itertools.count():
                result=target if n==0 else parent/f'{stem} ({n})'
                if os.path.lexists(result):continue
                Gio.File.new_for_path(str(stage)).move(Gio.File.new_for_path(str(result)),
                    Gio.FileCopyFlags.NOFOLLOW_SYMLINKS|Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE,None,None)
                return result

def move_item(src,target):
    validate(src)
    if src==target:return
    Gio.File.new_for_path(str(src)).move(Gio.File.new_for_path(str(target)),
        Gio.FileCopyFlags.NOFOLLOW_SYMLINKS|Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE,None,None)
def copy_item(src,target,progress=None,validated=False):
    if not validated:validate(src)
    if src.is_dir():
        if target.is_relative_to(src):raise ValueError('Choose a location outside the source folder.')
        target.mkdir()
        with os.scandir(src) as children:
            for child in children:copy_item(Path(child.path),target/child.name,progress)
    else:
        callback=None
        if progress:
            last=0
            def callback(current,total,*_):
                nonlocal last
                if current>last:
                    progress(current-last);last=current
        Gio.File.new_for_path(str(src)).copy(Gio.File.new_for_path(str(target)),Gio.FileCopyFlags.NOFOLLOW_SYMLINKS,None,callback)
def transfer(paths,parent,move=False,progress=None):
    if not parent.is_dir() or not mounted(parent) or parent.resolve()!=parent:raise ValueError('Open a writable folder first.')
    for p in paths:
        validate(p)
        if p.is_dir() and parent.is_relative_to(p):raise ValueError('Cannot paste a folder inside itself.')
        if move and os.path.lexists(parent/p.name):raise FileExistsError('Destination already exists: '+p.name)
        if move and p.stat().st_dev!=parent.stat().st_dev:raise ValueError('Between drives, use Copy instead of Cut.')
    for p in paths:
        if move:move_item(p,parent/p.name)
        else:copy_item(p,unique_name(parent/p.name),progress,validated=len(paths)==1)
def trash(paths):
    for p in paths:validate(p)
    for p in paths:Gio.File.new_for_path(str(p)).trash(None)

from collections import namedtuple
from collections import Counter
try:
    gi.require_version('GnomeDesktop','4.0')
    from gi.repository import GnomeDesktop
except (ValueError,ImportError):
    GnomeDesktop=None

class Deleted(namedtuple('_Deleted','name parent target uri mime identity')):
    __slots__=()
    @property
    def suffix(self):return Path(self.name).suffix
    def __str__(self):return str(self.parent/self.name)

def trash_entries():
    root=Gio.File.new_for_uri('trash:///');results=[]
    attrs='standard::*,time::modified,trash::orig-path,trash::deletion-date'
    children=root.enumerate_children(attrs,Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,None)
    try:
        for info in children:
            name=info.get_display_name()
            orig=info.get_attribute_byte_string('trash::orig-path')
            target=info.get_attribute_string('standard::target-uri')
            path=Gio.File.new_for_uri(target).get_path() if target else None
            local=Path(path) if path and not info.get_is_symlink() else None
            original=Path(os.fsdecode(orig)) if orig else Path(name)
            p=Deleted(original.name or name,original.parent,local,children.get_child(info).get_uri(),info.get_content_type() or '',identify(info))
            t=info.get_deletion_date() or info.get_modification_date_time()
            results.append((p,info.get_file_type()==Gio.FileType.DIRECTORY,info.get_size(),t.to_unix() if t else 0))
    finally:children.close(None)
    return results

def files_defaults():
    """Read compatible preferences. Never write to GNOME schemas."""
    result=dict(click='double',view='adaptive',folders=True,hidden=False,sort=1,reverse=False,thumbs='local-only',
                limit=512,grid_size=2,extra_buttons=True,back_button=8,forward_button=9)
    schemas=Gio.SettingsSchemaSource.get_default()
    if schemas is None:return result
    def setting(schema,key,fallback):
        s=schemas.lookup(schema,True)
        if not s or not s.has_key(key):return fallback
        return Gio.Settings.new_full(s,None,None).get_value(key).unpack()
    def pref(key,default):return setting('org.gnome.nautilus.preferences',key,default)
    for key,target in [('click-policy','click'),('show-hidden-files','hidden'),('show-image-thumbnails','thumbs'),
                       ('thumbnail-limit','limit'),('default-sort-in-reverse-order','reverse'),('mouse-use-extra-buttons','extra_buttons'),
                       ('mouse-back-button','back_button'),('mouse-forward-button','forward_button')]:
        result[target]=pref(key,result[target])
    result['folders']=setting('org.gtk.gtk4.Settings.FileChooser','sort-directories-first',True)
    result['view']={'icon-view':'grid','list-view':'list'}.get(pref('default-folder-viewer','icon-view'),'adaptive')
    result['sort']={'mtime':0,'name':1,'size':2,'type':3}.get(pref('default-sort-order','name'),1)
    if result['sort']==1 and result['reverse']:result['sort']=4
    result['grid_size']={'small':0,'medium':1,'large':3,'extra-large':5}.get(setting('org.gnome.nautilus.icon-view','default-zoom-level','medium'),2)
    return result

def trash_operation(items,restore):
    # Only top-level items currently reported by the desktop Trash backend.
    if not items or any(not isinstance(p,Deleted) for p in items):raise ValueError('Select items in Trash.')
    current={e[0] for e in trash_entries()}
    if not set(items).issubset(current):raise ValueError('Trash changed. Refresh and select again.')
    root=Gio.File.new_for_uri('trash:///');jobs=[];seen=set()
    for p in items:
        source=Gio.File.new_for_uri(p.uri)
        if not source.has_parent(root):raise ValueError('Invalid Trash location')
        if trash_identity(source)!=p.identity:raise ValueError('Item changed. Refresh and select again.')
        target=p.parent/p.name
        if restore:
            if not target.is_absolute() or not mounted(target) or not target.parent.is_dir() or target.parent.resolve()!=target.parent:
                raise ValueError('Original folder is unavailable: '+str(target.parent))
            if os.path.lexists(target) or target in seen:raise FileExistsError('Already exists: '+str(target))
            seen.add(target)
        jobs.append((p,source,target))
    for p,source,target in jobs:
        if trash_identity(source)!=p.identity:raise ValueError('Item changed. Refresh and select again.')
        if restore:
            source.move(Gio.File.new_for_path(str(target)),Gio.FileCopyFlags.NOFOLLOW_SYMLINKS|Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE,None,None)
        else:source.delete(None)

def trash_identity(file):
    info=file.query_info('standard::target-uri,trash::deletion-date,time::modified,standard::size',Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,None)
    return identify(info)

def identify(info):
    uri=info.get_attribute_string('standard::target-uri')
    location=Gio.File.new_for_uri(uri).get_path() if uri else None
    inode=None
    if location:
        try:
            st=os.lstat(location);inode=(st.st_dev,st.st_ino,st.st_ctime_ns)
        except OSError:pass
    return (uri,info.get_attribute_string('trash::deletion-date'),info.get_size(),info.get_attribute_uint64('time::modified'),inode)

def actual(p):
    return p.target if isinstance(p,Deleted) else p

@lru_cache(maxsize=3072)
def mime(p):
    if isinstance(p,Deleted) and p.mime:return p.mime
    mt=Gio.content_type_guess(p.name,None)[0]
    if mt=='application/octet-stream':
        mt=mimetypes.guess_type(p.name)[0] or mt
    return mt

FOLDER_ICON=Gio.ThemedIcon.new('folder')
def file_icon(p,d):
    if d:return FOLDER_ICON
    return themed_file_icon(mime(p))

@lru_cache(maxsize=256)
def themed_file_icon(mt):
    base=Gio.content_type_get_icon(mt)
    theme=Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    if isinstance(base,Gio.ThemedIcon):
        for name in base.get_names():
            if theme.has_icon(name):return Gio.ThemedIcon.new(name)
    family=mt.partition('/')[0]
    for name in (family+'-x-generic','text-x-generic','document-new-symbolic'):
        if theme.has_icon(name):return Gio.ThemedIcon.new(name)
    return base

def folder_style(p):
    if p is None or p.is_symlink():return 'folder'
    names={HOME:'user-home',HOME/'Documents':'folder-documents',DL:'folder-download',HOME/'Music':'folder-music',
           HOME/'Videos':'folder-videos',HOME/'Pictures':'folder-pictures',HOME/'Screenshots':'folder-pictures',HOME/'Desktop':'user-desktop'}
    counts=Counter()
    if p.name.startswith('.') or p.name in ('node_modules','__pycache__','venv') or p.name.lower().startswith('frame') or p.is_mount():return names.get(p,'folder')
    with os.scandir(p) as scan:
        for f in itertools.islice(scan,64):
            if f.name.startswith('.') or not f.is_file(follow_symlinks=False):continue
            family=(mimetypes.guess_type(f.name)[0] or '').split('/')[0]
            style={'video':'folder-videos','image':'folder-pictures','audio':'folder-music','text':'folder-documents'}.get(family)
            if f.name.lower().endswith(('.pdf','.docx','.xlsx','.odt')):style='folder-documents'
            if style:counts[style]+=1
    if counts:return counts.most_common(1)[0][0]
    fallback={'images':'folder-pictures','photos':'folder-pictures','screenshots':'folder-pictures','pictures':'folder-pictures',
              'audio':'folder-music','voiceovers':'folder-music','music':'folder-music','renders':'folder-videos',
              'video':'folder-videos','videos':'folder-videos','movies':'folder-videos','documents':'folder-documents'}
    return names.get(p,fallback.get(p.name.casefold(),'folder'))

# Small in-memory thumbnails only. No cache files are written by Dinuu.
thumb_workers=concurrent.futures.ThreadPoolExecutor(2,thread_name_prefix='icons')
phone_workers=concurrent.futures.ThreadPoolExecutor(1,thread_name_prefix='phone-icons')
thumb_local=threading.local()
@lru_cache(maxsize=220)
def thumb(path,mtime,n,mt):
    if not path or path.is_symlink() or not path.is_file():return None
    if phone_label(path) and not mt.startswith('image/'):return None
    if mt in ('image/png','image/jpeg','image/webp','image/bmp','image/gif') and n<48000000:
        return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path),176,176,True).apply_embedded_orientation()
    if phone_label(path) or not GnomeDesktop:return None
    if not hasattr(thumb_local,'factory'):
        thumb_local.factory=GnomeDesktop.DesktopThumbnailFactory.new(GnomeDesktop.DesktopThumbnailSize.NORMAL)
    factory=thumb_local.factory
    uri=path.as_uri();stamp=int(path.stat().st_mtime)
    cached=factory.lookup(uri,stamp)
    if cached:return GdkPixbuf.Pixbuf.new_from_file_at_scale(cached,176,176,True)
    if factory.can_thumbnail(uri,mt,stamp):return factory.generate_thumbnail(uri,mt,None)
    return None

@lru_cache(maxsize=1024)
def cached_folder_style(path,mtime):
    return folder_style(path)

def attach_icon(widget,e,pixels,folder_only=False,pane=None):
    p,d,n,t=e;path=actual(p)
    remote=phone_label(p)
    if getattr(widget,'picture',None) is not None:widget.picture.set_paintable(None)
    if hasattr(widget,'tag'):
        ext=p.suffix[1:].upper()
        tag=widget.tag
        tag.valid=not d and ext.isalnum() and 0<len(ext)<=5
        tag.set_visible(tag.valid and pixels>=48)
        if tag.valid and tag.get_text()!=ext:
            tag.set_text(ext)
            group=('paper' if ext in ('PDF','PPT','PPTX') else 'code' if ext in ('JS','TS','JSX','TSX','HTML','CSS','PY','JSON','SH','XML','XLS','XLSX') else 'package' if ext in ('APK','ZIP','7Z','GZ','DEB','RAR','TAR') else 'media' if mime(p).split('/')[0] in ('video','image','audio') else 'doc')
            tag.set_css_classes(['format-tag',group])
    if widget.get_pixel_size()!=pixels:widget.set_pixel_size(pixels)
    icon=file_icon(p,d)
    if widget.get_gicon()!=icon:widget.set_from_gicon(icon)
    widget.token=token=object()
    if path is None:return
    if remote:
        if d:
            style={'dcim':'folder-pictures','pictures':'folder-pictures','camera':'folder-pictures','movies':'folder-videos','music':'folder-music','download':'folder-download','downloads':'folder-download','documents':'folder-documents'}
            widget.set_from_icon_name(style.get(p.name.casefold(),'folder'));return
        if n>8*1024**2 or not mime(p).startswith('image/'):return
    mt=mime(p) if not d else ''
    if not d and (folder_only or not (mt.startswith(('image/','video/')) or mt=='application/pdf') or sensitive(p)):return
    def work():
        if widget.token is not token:return None
        if remote and TRANSFERS.is_set():
            GLib.timeout_add(600,start)
            return None
        if d:return cached_folder_style(path,t)
        return thumb(path,t,n,mt)
    def complete(f):
        try:out=f.result()
        except Exception:return
        if out is None:return
        def display():
            if widget.token is token:
                if d:widget.set_from_icon_name(out)
                elif hasattr(widget,'picture'):
                    texture=Gdk.Texture.new_for_pixbuf(out)
                    if widget.picture is None:
                        frame=widget.get_parent()
                        if not isinstance(frame,Gtk.Overlay):return
                        widget.picture=Gtk.Picture(can_shrink=True,content_fit=Gtk.ContentFit.CONTAIN)
                        frame.add_overlay(widget.picture);frame.set_clip_overlay(widget.picture,True)
                        widget.picture.insert_after(frame,widget)
                    widget.picture.set_paintable(texture)
                    if hasattr(widget,'tag'):widget.tag.set_visible(False)
                    widget.clear()
                else:widget.set_from_paintable(Gdk.Texture.new_for_pixbuf(out))
        GLib.idle_add(display)
    def start():
        if widget.token is not token:return
        if remote and TRANSFERS.is_set():
            GLib.timeout_add(550,start);return
        (phone_workers if remote else thumb_workers).submit(work).add_done_callback(complete)
    if pane is None:GLib.timeout_add(450 if remote else 65,start)
    else:
        pane.icon_queue[widget]=start
        pane.schedule_icons()


def kind(e):
    if e[1]:return 'folder','accent'
    s=e[0].suffix.lower()
    if s in ('.js','.jsx','.py','.ts','.tsx','.html','.css','.json','.sh'):return 'text-x-generic','green'
    t=(mimetypes.guess_type(e[0].name)[0] or '').split('/')[0]
    return {'image':('image-x-generic','green'),'audio':('audio-x-generic','accent'),'video':('video-x-generic','accent')}.get(t,('text-x-generic','muted'))
def pretty(t):
    d=datetime.datetime.fromtimestamp(t)
    return d.strftime('%H:%M' if d.date()==datetime.date.today() else '%d %b %Y')

class Pane(Gtk.Box):
    def __init__(self,win,place):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=4,hexpand=True,vexpand=True)
        self.w=win;self.add_css_class('pane')
        self.history=[place];self.index=0;self.place=place;self.rev=0;self.items=[];self.display=[]
        self.pending=0;self.setting=False;self.grid=False;self.closed=False;self.loading=False;self.error=None
        self.page_cancel=None
        self.hidden=win.settings['hidden'];self.watch=None;self.monitor_timer=0;self.mode=1 if isinstance(place,Path) else 0
        self.line=box(gap=2)
        self.scan_timer=0;self.scan_cancel=None;self.scan_groups={};self.scan_note=''
        self.stop_button=button('Stop',self.stop_scan,'process-stop')
        self.stop_button.set_visible(False);self.line.append(self.stop_button)
        self.title=label('','title2',True);self.append(self.title)
        self.title.set_margin_start(16);self.title.set_visible(False)
        self.sort_modes=(0,1,4,2,3)  # Keep existing saved IDs for Size and Type.
        self.sort=Gtk.DropDown.new_from_strings(['Modified','Name A–Z','Name Z–A','Size','Type']);self.sort.set_selected(self.mode)
        self.sort.connect('notify::selected',self.resort);self.line.append(self.sort)
        self.view_button=tool('view-grid','Grid / list',self.swap_view);self.line.append(self.view_button)
        self.zoom_label=label('','muted');self.zoom_label.set_tooltip_text('Ctrl + scroll • Ctrl + 0 to reset')
        self.zoom_label.connect('notify::label',lambda z,*_:self.view_button.set_tooltip_text(
            'Grid / list · '+z.get_text()+' · Ctrl + scroll to zoom'))
        self.user_mode=None
        self.zoom_delta=0
        self.bound_lines=set();self.zoom_tick=0
        self.search=Gtk.Entry(placeholder_text='Type to search this folder',hexpand=True)
        self.search.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY,'system-search-symbolic')
        self.search.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY,'edit-clear-symbolic')
        self.search.set_visible(False)
        self.search.connect('icon-release',lambda e,i:self.close_search() if i==Gtk.EntryIconPosition.SECONDARY else None)
        self.search.connect('activate',self.open_match)
        self.search.connect('changed',self.filter);self.append(self.search)
        self.sc=Gtk.ScrolledWindow(vexpand=True);self.sc.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        self.sc.get_hadjustment().connect("changed",lambda *_:self.fit_columns())
        self.icon_queue={};self.icon_timer=0
        self.sc.get_vadjustment().connect('value-changed',self.schedule_icons)
        self.sc.get_vadjustment().connect('changed',self.schedule_icons)
        self.sc.connect('map',self.schedule_icons)
        self.sc.set_min_content_height(100);self.surface=Gtk.Overlay(vexpand=True)
        self.surface.set_child(self.sc);self.append(self.surface)
        self.empty_mark=box(True,10)
        self.empty_mark.set_halign(Gtk.Align.CENTER);self.empty_mark.set_valign(Gtk.Align.CENTER)
        self.empty_mark.set_can_target(False);self.empty_mark.add_css_class('empty-mark')
        self.empty_icon=icon('folder',64)
        self.empty_icon.set_halign(Gtk.Align.CENTER)
        self.empty_text=Gtk.Label(xalign=0.5,justify=Gtk.Justification.CENTER)
        self.empty_px=0
        self.empty_mark.append(self.empty_icon);self.empty_mark.append(self.empty_text)
        self.empty_mark.set_visible(False);self.surface.add_overlay(self.empty_mark)
        self.surface.set_clip_overlay(self.empty_mark,True)
        for adj in (self.sc.get_hadjustment(),self.sc.get_vadjustment()):
            adj.connect('notify::page-size',self.size_empty)
        self.band=Gtk.Box(halign=Gtk.Align.START,valign=Gtk.Align.START,can_target=False,visible=False)
        self.band.add_css_class('marquee');self.surface.add_overlay(self.band)
        self.surface.set_clip_overlay(self.band,True)
        wheel=Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        wheel.connect('scroll',self.wheel);self.sc.add_controller(wheel)
        cloud=Gtk.DropTarget.new(str,Gdk.DragAction.COPY)
        cloud.connect('drop',self.drive_drop);self.sc.add_controller(cloud)
        self.status=label('','muted',True)
        self.status.connect('notify::label',lambda l,*_:l.set_tooltip_text(l.get_text()))
        self.search.set_margin_start(16)
        self.sweep=None;self.scroll_tick=0
        self.anchor=None
        self.store=Gtk.StringList.new([]);self.selection=Gtk.MultiSelection.new(self.store)
        self.selection.connect('selection-changed',self.changed)
        left=Gtk.GestureDrag(button=1)
        left.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        left.connect('drag-begin',self.start_sweep)
        left.connect('drag-update',self.update_sweep)
        left.connect('drag-end',self.finish_sweep)
        left.connect('cancel',lambda *_:self.end_sweep())
        self.sc.add_controller(left)
        self.build_view()
        for widget in [self]:
            click=Gtk.GestureClick(button=0);click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            click.connect('pressed',lambda *_:self.w.activate_pane(self));widget.add_controller(click)
            focus=Gtk.EventControllerFocus();focus.connect('enter',lambda *_:self.w.activate_pane(self));widget.add_controller(focus)
    def drive_drop(self,controller,val,x,y):
        win=self.w.drive_window
        if not win or val!=win.drag_key or not win.drag_rows or self.place=='Trash':return False
        i=self.index_at(x,y)
        dest=self.display[i][0] if i is not None and self.display[i][1] else self.place
        return win.download(win.client,list(win.drag_rows),dest)
    def drop(self,controller,val,x,y):
        if not isinstance(val,Gdk.FileList):return False
        i=self.index_at(x,y)
        dest=self.display[i][0] if i is not None and self.display[i][1] else self.place
        if self.place=='Trash' or not isinstance(dest,Path):
            self.w.tell('Drop inside a local folder');return False
        paths=[f.get_path() for f in val.get_files()]
        if not paths or not all(paths):return False
        paths=[Path(f) for f in paths]
        if dest in paths:
            self.w.tell('Choose a different destination folder');return False
        self.w.activate_pane(self)
        drag=controller.get_current_drop().get_drag()
        local=drag is not None and drag==self.w.local_drag
        self.w.paste(paths,False,True,dest,local)
        return True
    def open_search(self):
        self.search.set_visible(True)
        self.search.grab_focus()
    def close_search(self):
        self.search.set_text('')
        self.search.set_visible(False)
        self.view.grab_focus()
    def open_match(self,*_):
        if self.pending:GLib.source_remove(self.pending);self.pending=0;self.render()
        if self.display:self.w.open_item(self.display[0])
    def wheel(self,ctrl,dx,dy):
        state=ctrl.get_current_event_state()
        if not state & Gdk.ModifierType.CONTROL_MASK:
            # Direct discrete-wheel movement. Leave smooth touchpad input
            # and modified gestures to GTK.
            if state or not dy or ctrl.get_unit()!=Gdk.ScrollUnit.WHEEL:return False
            adj=self.sc.get_vadjustment()
            if adj.get_upper()<=adj.get_page_size():return False
            adj.set_value(adj.get_value()+dy*adj.get_page_size()**(2/3))
            return True
        self.w.activate_pane(self)
        self.zoom_delta+=dy
        if abs(self.zoom_delta)>=0.7:
            self.zoom(1 if self.zoom_delta<0 else -1);self.zoom_delta=0
        return True
    def pixels(self):
        self.sizes=[48,64,80,96,112,128,160,192] if self.grid else [20,26,32,40,48,64,80,96]
        self.sizekey='grid_size' if self.grid else 'list_size'
        index=self.w.settings.get(self.sizekey,2)
        return self.sizes[max(0,min(len(self.sizes)-1,index))]
    def zoom(self,step):
        old=self.pixels()
        index=2 if step==0 else self.sizes.index(old)+step
        if not 0<=index<len(self.sizes) or self.sizes[index]==old:return
        self.w.settings[self.sizekey]=index
        self.w.defer_zoom_save()
        for pane in self.w.tab:
            if pane.grid==self.grid and not pane.zoom_tick:
                pane.zoom_tick=pane.add_tick_callback(pane.resize_icons)
    def resize_icons(self,*_):
        self.zoom_tick=0
        if self.closed:return False
        pixels=self.pixels()
        if pixels==self.applied_pixels:return False
        self.applied_pixels=pixels
        self.fit_columns()
        self.end_sweep()
        self.schedule_icons()
        self.zoom_label.set_text(f'{pixels} px')
        # Keep the GTK model, scroll anchor, selection and thumbnail textures.
        for line in tuple(self.bound_lines):
            self.size_line(line,pixels,self.grid)
            pic=line.pic
            pic.tag.set_visible(pic.tag.valid and pixels>=48 and (pic.picture is None or pic.picture.get_paintable() is None))
        return False
    @staticmethod
    def size_line(line,pixels,grid):
        line.frame.set_size_request(pixels,pixels)
        line.pic.set_pixel_size(pixels)
        if grid:line.set_size_request(max(84,pixels),-1)
    def schedule_icons(self,*_):
        if self.closed or not self.icon_queue or self.icon_timer:return
        delay=260 if phone_label(self.place) else 75
        self.icon_timer=GLib.timeout_add(delay,self.dispatch_icons,priority=GLib.PRIORITY_LOW)
    def dispatch_icons(self):
        self.icon_timer=0
        if self.closed or not self.sc.get_mapped():return False
        remote=phone_label(self.place)
        if remote and TRANSFERS.is_set():
            self.schedule_icons();return False
        # Schedule only the viewport and one nearby local row. Bound GTK
        # cells extend much further and are often recycled before display.
        height=self.view.get_height()
        margin=0 if remote else self.applied_pixels+36
        ready=[]
        for pic in self.icon_queue:
            if not pic.get_mapped():continue
            ok,r=pic.compute_bounds(self.view)
            if not ok or not r.get_height():continue
            distance=max(r.get_y()-height,-r.get_y()-r.get_height())
            if distance<=margin:ready.append((distance,pic))
        ready.sort(key=lambda pair:pair[0])
        limit=3 if remote else 16
        for _,pic in ready[:limit]:self.icon_queue.pop(pic)()
        if len(ready)>limit:self.schedule_icons()
        return False
    def unbind(self,_,item):
        line=item.get_child()
        self.bound_lines.discard(line)
        self.icon_queue.pop(line.pic,None)
        line.pic.token=None
    def column_limit(self,pixels):
        # GTK keeps 32 rows of max_columns cells, even in narrow panes.
        width=self.sc.get_width() or 1040
        return max(1,min(16,width//(max(84,pixels)+20)+1))
    def fit_columns(self):
        if self.grid and not self.closed and isinstance(getattr(self,'view',None),Gtk.GridView):
            limit=self.column_limit(self.applied_pixels)
            if self.view.get_max_columns()!=limit:self.view.set_max_columns(limit)
    def build_view(self):
        self.end_sweep()
        self.icon_queue.clear()
        if self.icon_timer:GLib.source_remove(self.icon_timer);self.icon_timer=0
        self.bound_lines.clear()
        pixels=self.applied_pixels=self.pixels()
        self.zoom_label.set_text(f'{pixels} px')
        first=self.selection.get_selection().get_minimum() if self.selection.get_selection().get_size() else None
        old=getattr(self,'view',None)
        if old is not None:
            pos=old.get_vadjustment()
            if pos and pos.get_upper()>0 and pos.get_value()>0:
                first=int(len(self.display)*pos.get_value()/pos.get_upper())
        factory=Gtk.SignalListItemFactory()
        factory.connect('setup',self.setup,self.grid);factory.connect('bind',self.bind,self.grid)
        factory.connect('unbind',self.unbind)
        self.view=(Gtk.GridView(model=self.selection,factory=factory,min_columns=1,max_columns=self.column_limit(pixels))
                   if self.grid else Gtk.ListView(model=self.selection,factory=factory))
        # GTK single-click mode selects on hover, which loses Ctrl selections.
        self.view.connect('activate',self.activate_row)
        self.press_target=None
        mark=Gtk.GestureClick(button=1)
        mark.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        mark.connect('pressed',self.mark_pressed)
        mark.connect('released',self.mark_released)
        mark.connect('stopped',lambda *_:setattr(self,'press_target',None))
        self.view.add_controller(mark)
        self.view.set_enable_rubberband(False)
        drag=Gtk.DragSource(actions=Gdk.DragAction.COPY,button=1)
        drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drag.connect('prepare',self.drag)
        drag.connect('drag-begin',self.drag_begin)
        drag.connect('drag-end',self.drag_end)
        self.view.add_controller(drag);drag.group(mark)
        right=Gtk.GestureDrag(button=3)
        right.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right.connect('drag-begin',self.right_start)
        right.connect('drag-update',self.right_update)
        right.connect('drag-end',self.right_end)
        right.connect('cancel',lambda *_:self.band.set_visible(False))
        self.view.add_controller(right)
        middle=Gtk.GestureClick(button=2)
        middle.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        middle.connect('pressed',self.middle_click)
        self.view.add_controller(middle)
        drop=Gtk.DropTarget.new(Gdk.FileList,Gdk.DragAction.COPY)
        drop.connect('drop',self.drop);self.view.add_controller(drop)
        self.sc.set_child(self.view)
        if first is not None and first<len(self.display):self.view.scroll_to(first,Gtk.ListScrollFlags.NONE,None)
        self.view_button.get_child().get_first_child().set_from_icon_name('view-list-symbolic' if self.grid else 'view-grid-symbolic')
    def middle_click(self,gesture,n,x,y):
        i=self.index_at(x,y)
        if i is not None and self.place!='Trash' and self.display[i][1]:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.w.new_tab(self.display[i][0])
    def mark_pressed(self,gesture,presses,x,y):
        state=gesture.get_current_event_state()
        ctrl=bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift=bool(state & Gdk.ModifierType.SHIFT_MASK)
        self.press_target=None
        i=self.index_at(x,y)
        self.leave_search()
        if i is None:
            self.drag_selection=(None,None,None)
            if not (ctrl or shift):self.clear_selection()
            return
        self.drag_selection=(self.display,i,self.selection.get_selection().copy())
        if not (ctrl or shift):
            self.anchor=i
            if presses==1 and self.w.settings['click']=='single':
                self.press_target=(self.display,i)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.w.activate_pane(self)
        self.mark_item(i,ctrl,shift)
    def index_at(self,x,y):
        row=self.view.pick(x,y,Gtk.PickFlags.NON_TARGETABLE)
        while row and row.get_parent()!=self.view:row=row.get_parent()
        if row:
            tile=row.get_first_child()
            if not tile:return None
            ok,r=tile.compute_bounds(self.view)
            if not ok or not (r.get_x()<=x<r.get_x()+r.get_width() and r.get_y()<=y<r.get_y()+r.get_height()):return None
            i=getattr(tile,'file_index',None)
            if i is not None and i<len(self.display):return i
    def mark_released(self,gesture,presses,x,y):
        target,self.press_target=self.press_target,None
        if target and target[0] is self.display and self.index_at(x,y)==target[1]:
            # Finish GTK's normal selection handling before navigating.
            def activate():
                if not self.closed and self.display is target[0]:
                    self.activate_row(self.view,target[1])
            GLib.idle_add(activate)
    def clear_selection(self):
        self.anchor=None
        self.press_target=None
        self.selection.unselect_all()
    def mark_item(self,i,ctrl,shift):
        if shift:
            if self.anchor is None:
                selected=self.selection.get_selection()
                self.anchor=selected.get_minimum() if selected.get_size() else i
            self.selection.select_range(min(i,self.anchor),abs(i-self.anchor)+1,not ctrl)
        else:
            self.anchor=i
            if self.selection.is_selected(i):self.selection.unselect_item(i)
            else:self.selection.select_item(i,False)
    def activate_row(self,view,n):
        if n>=len(self.display):return
        self.w.activate_pane(self)
        if self.place=='Trash':
            if not self.selection.is_selected(n):self.selection.select_item(n,True)
            if not self.w.settings.get('click')=='single' and not self.w.panel.get_visible():self.w.toggle_preview()
            return
        self.w.open_item(self.display[n])
    def swap_view(self):
        self.grid=not self.grid;self.user_mode=self.grid;self.build_view()
    def setup(self,_,item,grid):
        self.make_tile(item,grid,self.pixels(),self.file_tooltip)
    @staticmethod
    def make_tile(item,grid,pixels,tooltip):
        line=pad(box(grid,3 if grid else 8),4 if grid else 2)
        line.add_css_class('filetile')
        # Updating tooltip-text on every recycle forces repeated GTK queries.
        # Resolve the current path only when GTK actually needs a tooltip.
        line.set_has_tooltip(True)
        line.connect('query-tooltip',tooltip)
        line.set_margin_start(16 if grid else 18)
        line.set_margin_end(4 if grid else 8)
        if grid:line.set_halign(Gtk.Align.CENTER)
        item.set_child(line)
        line.pic=Gtk.Image(pixel_size=pixels)
        frame=Gtk.Overlay();line.frame=line.pic;line.frame.set_size_request(pixels,pixels);frame.set_child(line.pic)
        line.pic.picture=None
        line.pic.tag=Gtk.Label(halign=Gtk.Align.END,valign=Gtk.Align.END,can_target=False,visible=False)
        frame.add_overlay(line.pic.tag);frame.set_clip_overlay(line.pic.tag,True)
        line.mark=Gtk.Image(pixel_size=16,halign=Gtk.Align.START,valign=Gtk.Align.START if grid else Gtk.Align.CENTER)
        line.mark.add_css_class('pickmark')
        line.mark.set_tooltip_text('Select or deselect without opening')
        if grid:frame.add_overlay(line.mark)
        else:line.append(line.mark)
        item.connect('notify::selected',Pane.update_mark)
        line.append(frame)
        # File names must remain readable even without spaces (camera IDs,
        # release names, etc.). Let GTK reflow them at the actual tile width.
        line.text=Gtk.Label(xalign=0,hexpand=True,wrap=True,wrap_mode=Pango.WrapMode.WORD_CHAR)
        line.append(line.text)
        if grid:
            line.set_size_request(max(84,pixels),-1);line.text.set_xalign(.5);line.text.set_max_width_chars(10)
            line.text.set_justify(Gtk.Justification.CENTER)
            line.text.set_valign(Gtk.Align.START)
        else:
            line.size=label('','muted');line.size.set_width_chars(9);line.size.set_xalign(1);line.append(line.size)
            line.date=label('','muted');line.date.set_width_chars(12);line.date.set_xalign(1);line.append(line.date)
    @staticmethod
    def update_mark(item,*_):
        line=item.get_child()
        if line:
            symbol='object-select-symbolic' if item.get_selected() else 'list-add-symbolic'
            if line.mark.get_icon_name()!=symbol:line.mark.set_from_icon_name(symbol)
    def file_tooltip(self,line,x,y,keyboard,tooltip):
        if line not in self.bound_lines or line.file_index>=len(self.display):return False
        tooltip.set_text(str(self.display[line.file_index][0]))
        return True
    def bind(self,_,item,grid):
        e=self.display[item.get_position()];p,d,n,t=e;line=item.get_child()
        line.file_index=item.get_position()
        self.update_mark(item)
        opt=self.w.settings
        skip=(self.place in SCAN_VIEWS or opt['thumbs']=='never' or n>opt['limit']*1024**2 or
              (opt['thumbs']=='local-only' and (phone_label(p) or not actual(p))))
        self.bound_lines.add(line)
        if line.pic.get_pixel_size()!=self.applied_pixels:self.size_line(line,self.applied_pixels,grid)
        attach_icon(line.pic,e,self.applied_pixels,skip,self)
        caption=basename(p) if isinstance(p,Path) else p.name
        if self.place in SCAN_VIEWS:
            gid=self.scan_groups.get(p)
            caption=(f'Group {gid}  ·  ' if gid else '')+caption
            if not grid:caption+='\n'+str(p.parent)
        line.text.set_text(caption)
        if not grid:line.size.set_text('Folder' if d else size(n));line.date.set_text(pretty(t) if t else '')
    def drag(self,source,x,y):
        if self.place=='Trash':return None
        i=self.index_at(x,y)
        if i is None:return None
        self.press_target=None
        rows,start,old=self.drag_selection
        if rows is not self.display or i!=start:return None
        if old.contains(i):
            self.selection.set_selection(old,Gtk.Bitset.new_range(0,len(rows)))
        elif not self.selection.is_selected(i):self.selection.select_item(i,True)
        paths=self.paths()
        return Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list([Gio.File.new_for_path(str(p)) for p in paths]))
    def drag_begin(self,source,drag):
        self.w.local_drag=drag
        Gtk.DragIcon.set_child(Gtk.DragIcon.get_for_drag(drag),pad(label(f'{len(self.paths())} selected','primary'),8))
    def drag_end(self,source,drag,delete):
        self.w.local_drag=None
    def leave_search(self):
        focus=self.w.get_focus()
        if focus and (focus==self.search or focus.is_ancestor(self.search)):
            self.w.set_focus(None)
    def start_sweep(self,gesture,x,y):
        hit=self.sc.pick(x,y,Gtk.PickFlags.DEFAULT)
        if not hit or not (hit==self.view or hit.is_ancestor(self.view)):
            gesture.set_state(Gtk.EventSequenceState.DENIED);return
        # Reserve icons and names for opening and file transfers. The space
        # around them and the plus/check control start live selection.
        i=self.index_at(x,y)
        picked=self.view.pick(x,y,Gtk.PickFlags.DEFAULT)
        mark=i is not None and picked and picked.has_css_class('pickmark')
        if i is not None and not mark:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.leave_search();self.w.activate_pane(self)
        self.press_target=None;self.drag_selection=(None,None,None)
        state=gesture.get_current_event_state()
        ctrl=bool(state&Gdk.ModifierType.CONTROL_MASK)
        shift=bool(state&Gdk.ModifierType.SHIFT_MASK)
        old=self.selection.get_selection().copy()
        offset=self.sc.get_vadjustment().get_value()
        self.view.set_can_target(False)
        self.sweep=dict(x=x,y=y+offset,offset=offset,old=old,ctrl=ctrl,mark=i if mark else None,
                        bounds={},moving=False,delta=(0,0),last_offset=None)
        if mark:self.mark_item(i,ctrl,shift)
        elif not (ctrl or shift):self.clear_selection()
    def update_sweep(self,gesture,dx,dy):
        s=self.sweep
        if not s or (not s['moving'] and max(abs(dx),abs(dy))<4):return
        s['moving']=True;s['delta']=(dx,dy)
        self.paint_sweep()
        if not self.scroll_tick and self.edge_speed():
            self.scroll_tick=self.view.add_tick_callback(self.scroll_sweep)
    def edge_speed(self):
        s=self.sweep
        y=s['y']-s['offset']+s['delta'][1]
        h=self.view.get_height()
        return max(-22,min(22,min(0,y-18)+max(0,y-h+18)))
    def scroll_sweep(self,view,clock):
        speed=self.edge_speed() if self.sweep else 0
        if speed:
            adj=self.sc.get_vadjustment();prev=adj.get_value()
            adj.set_value(prev+speed)
            if adj.get_value()!=prev:
                self.paint_sweep();return True
        self.scroll_tick=0
        return False
    def paint_sweep(self):
        s=self.sweep
        dx,dy=s['delta'];offset=self.sc.get_vadjustment().get_value()
        x,y=s['x'],s['y']
        x2=x+dx;y2=y+dy+offset-s['offset']
        left,right=sorted((x,x2));top,bottom=sorted((y,y2))
        bounds=s['bounds']
        if s['mark'] is None and s['last_offset']!=offset:
            for row in self.view:
                i=getattr(row.get_first_child(),'file_index',None)
                if i is None or i>=len(self.display) or not row.get_mapped():continue
                ok,r=row.get_first_child().compute_bounds(self.view)
                if ok:bounds[i]=(r.get_x(),r.get_y()+offset,r.get_x()+r.get_width(),r.get_y()+offset+r.get_height())
            s['last_offset']=offset
        bits=Gtk.Bitset.new_empty()
        if s['mark'] is not None:
            start=s['mark']
            end=self.index_at(max(0,min(x2,self.view.get_width()-1)),max(0,min(y2-offset,self.view.get_height()-1)))
            if end is None:return
            bits=s['old'].copy()
            a,n=min(start,end),abs(end-start)+1
            if s['old'].contains(start):bits.remove_range(a,n)
            else:bits.add_range(a,n)
        else:
            self.band.set_margin_start(max(0,int(left)))
            self.band.set_margin_top(max(0,int(top-offset)))
            self.band.set_size_request(max(1,int(min(right,self.view.get_width())-max(0,left))),
                                       max(1,int(min(bottom-offset,self.view.get_height())-max(0,top-offset))))
            self.band.set_visible(True)
            for i,(l,t,r,b) in bounds.items():
                if l<=right and r>=left and t<=bottom and b>=top:bits.add(i)
            if s['ctrl']:bits.difference(s['old'])
        if not bits.equals(self.selection.get_selection()):
            self.selection.set_selection(bits,Gtk.Bitset.new_range(0,len(self.display)))
    def finish_sweep(self,gesture,dx,dy):
        if self.sweep and (dx,dy)!=self.sweep['delta']:self.update_sweep(gesture,dx,dy)
        self.end_sweep()
    def end_sweep(self):
        if not self.sweep:return
        if self.scroll_tick:
            self.view.remove_tick_callback(self.scroll_tick);self.scroll_tick=0
        self.view.set_can_target(True)
        self.band.set_visible(False);self.sweep=None
        if not self.closed and self.w.pane==self:self.w.preview()
    def right_start(self,gesture,x,y):
        self.leave_search()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.w.activate_pane(self)
        self.right_origin=(x,y,self.display,self.selection.get_selection().copy(),gesture.get_current_event_state())
        self.swept=False
    def right_update(self,gesture,dx,dy):
        x,y,rows,old,state=self.right_origin
        if rows is not self.display or (not self.swept and max(abs(dx),abs(dy))<6):return
        self.swept=True
        left,top=min(x,x+dx),min(y,y+dy)
        width,height=max(1,abs(dx)),max(1,abs(dy))
        self.band.set_margin_start(max(0,int(left)));self.band.set_margin_top(max(0,int(top)))
        self.band.set_size_request(int(width),int(height));self.band.set_visible(True)
        bits=old.copy() if state&Gdk.ModifierType.CONTROL_MASK else Gtk.Bitset.new_empty()
        for row in self.view:
            i=getattr(row.get_first_child(),'file_index',None)
            if i is None or i>=len(rows) or not row.get_mapped():continue
            ok,r=row.get_first_child().compute_bounds(self.view)
            if ok and r.get_x()<left+width and r.get_x()+r.get_width()>left and r.get_y()<top+height and r.get_y()+r.get_height()>top:
                bits.add(i)
        self.selection.set_selection(bits,Gtk.Bitset.new_range(0,len(rows)))
    def right_end(self,gesture,dx,dy):
        self.band.set_visible(False)
        x,y,rows,old,state=self.right_origin
        if self.swept or rows is not self.display or not gesture.get_widget():return
        i=self.index_at(x,y)
        ctrl=bool(state&Gdk.ModifierType.CONTROL_MASK)
        shift=bool(state&Gdk.ModifierType.SHIFT_MASK)
        if i is not None and (ctrl or shift):
            self.mark_item(i,ctrl,shift);return
        if i is None:self.selection.unselect_all()
        elif not self.selection.is_selected(i):self.selection.select_item(i,True)
        self.w.menu(self.sc,x,y)
    def paths(self):
        s=self.selection.get_selection()
        return [self.display[s.get_nth(i)][0] for i in range(s.get_size())]
    def first(self):
        s=self.selection.get_selection()
        return self.display[s.get_minimum()] if s.get_size() else None
    def size_empty(self,*_):
        if not self.empty_mark.get_visible():return
        width=self.sc.get_hadjustment().get_page_size() or self.surface.get_width() or 760
        height=self.sc.get_vadjustment().get_page_size() or self.surface.get_height() or 400
        px=int(max(18,min(48,height*.11,width/max(8,len(self.empty_text.get_text())*.75))))
        if px==self.empty_px:return
        self.empty_px=px
        attrs=Pango.AttrList()
        attrs.insert(Pango.attr_size_new_absolute(px*Pango.SCALE))
        self.empty_text.set_attributes(attrs)
        self.empty_icon.set_pixel_size(round(px*2.5))
    def update_empty(self):
        p=self.place
        if self.display or self.loading or self.error or p in PHONE_PARTIAL or p in SCAN_VIEWS:
            self.empty_mark.set_visible(False);return
        if self.search.get_text().strip():symbol,text='system-search','No matches'
        elif p=='Trash':symbol,text='user-trash','Trash is empty'
        elif p in ('Workspace','This week'):symbol,text='document-open-recent','No recent files'
        else:symbol,text='folder','Folder is empty'
        self.empty_icon.set_from_icon_name(symbol+'-symbolic')
        self.empty_text.set_text(text);self.empty_mark.set_visible(True);self.size_empty()
    def changed(self,*_,status_only=False):
        if self.setting or self.closed:return
        self.update_empty()
        n=self.selection.get_selection().get_size()
        message=f'{len(self.display):,} items'+(f'   ·   {n} selected' if n else '')
        if self.place=='Trash':message+='   ·   Sorted by deletion time' if self.mode==0 else '   ·   System Trash'
        if self.place in SCAN_VIEWS:
            self.status.set_text(message+' · '+self.scan_note)
        else:
            if self.place in PHONE_PARTIAL:message+='   ·   Partial listing · Android could not list the full folder'
            if self.place=='This week':message+='   ·   Top level of 4 folders'
            self.status.set_text('Loading…' if self.loading else self.error or message)
            self.status.set_tooltip_text(self.error or ('Top level of Downloads, Screenshots, Videos and Documents' if self.place=='This week' else None))
        if not status_only and self.w.pane==self and not self.sweep:self.w.preview()
    def filter(self,*_):
        if self.setting:return
        if self.pending:GLib.source_remove(self.pending)
        def update():
            self.pending=0;self.render()
        self.pending=GLib.timeout_add(65,update)
    def sort_key(self):
        return 'sort' if isinstance(self.place,Path) else 'sort:'+self.place
    def apply_sort(self,mode):
        self.mode=mode
        self.setting=True
        try:self.sort.set_selected(self.sort_modes.index(mode))
        finally:self.setting=False
    def resort(self,*_):
        if self.setting or self.closed:return
        selected=self.sort.get_selected()
        if selected>=len(self.sort_modes):return
        mode=self.sort_modes[selected]
        if mode==self.mode:return
        self.w.remember_sort(self.sort_key(),mode)
    def render(self,keep_scroll=False):
        if self.closed:return
        adj=self.sc.get_vadjustment()
        offset=adj.get_value() if keep_scroll else 0
        q=self.search.get_text().casefold()
        rows=[e for e in self.items if q in (str(e[0]) if self.place in SCAN_VIEWS else e[0].name).casefold()] if q else self.items.copy()
        if self.mode in (1,4):
            rows.sort(key=lambda e:GLib.utf8_collate_key_for_filename(e[0].name.casefold(),-1),reverse=self.mode==4)
        else:
            key={0:lambda e:-e[3],2:lambda e:-e[2],3:lambda e:(e[0].suffix.casefold(),e[0].name.casefold())}[self.mode]
            rows.sort(key=key,reverse=self.w.settings['reverse'] and isinstance(self.place,Path))
        if self.place=='Duplicates' and self.mode==2:
            rows.sort(key=lambda e:(-e[2],self.scan_groups.get(e[0],0)))
        if self.w.settings['folders'] and isinstance(self.place,Path):rows.sort(key=lambda e:not e[1])
        if q:rows.sort(key=lambda e: (e[0].name.casefold()!=q,not e[0].name.casefold().startswith(q)))
        self.end_sweep()
        self.setting=True
        self.anchor=None
        self.drag_selection=(None,None,None)
        self.right_origin=(0,0,None,None,0)
        self.band.set_visible(False)
        self.selection.unselect_all()
        previous=self.display
        self.display=rows
        # Preserve the visible GTK rows on a refresh, especially when only a
        # few entries were removed from a directory with many thumbnails.
        start=tail=0
        if keep_scroll:
            limit=min(len(rows),len(previous))
            while start<limit and previous[start]==rows[start]:start+=1
            while tail<limit-start and previous[-1-tail]==rows[-1-tail]:tail+=1
        removed=len(previous)-start-tail
        added=rows[start:len(rows)-tail]
        if removed or added:
            self.store.splice(start,removed,[e[0].name for e in added])
        if rows and q and not keep_scroll and self.place not in SCAN_VIEWS:self.selection.select_item(0,True)
        adj.set_value(offset)
        if keep_scroll and (removed or added) and offset:
            # GTK recalculates the scroll range during the next allocation.
            # Apply the saved offset after layout, clamped to the new bottom.
            rev=self.rev
            def restore():
                if not self.closed and self.rev==rev and self.display is rows:
                    adj.set_value(min(offset,max(0,adj.get_upper()-adj.get_page_size())))
                return False
            GLib.idle_add(restore,priority=GLib.PRIORITY_LOW)
        self.setting=False;self.changed()
    def go(self,p,reveal=None):
        if p!=self.place:
            self.history=self.history[:self.index+1]+[p];self.index+=1
        self.load(True,reveal)
    def move(self,n):
        if 0<=self.index+n<len(self.history):
            self.w.activate_pane(self)
            self.index+=n;self.load(True)
    def stop_scan(self):
        if self.scan_cancel is None:return
        self.scan_cancel.set();self.scan_cancel=None
        if self.scan_timer:GLib.source_remove(self.scan_timer);self.scan_timer=0
        self.stop_button.set_visible(False);self.loading=False
        self.scan_note='Stopped · F5 to rescan';self.sort.set_sensitive(True)
        if not self.closed:self.changed()
    def start_scan(self):
        self.scan_cancel=cancel=threading.Event()
        events=queue.Queue(maxsize=8)
        self.stop_button.set_visible(True);self.sort.set_sensitive(False)
        roots=scan_roots()
        self.status.set_tooltip_text('Scan locations · '+', '.join(map(str,roots)))
        def update():
            if self.closed or self.scan_cancel is not cancel:return False
            if self.sweep:return True
            try:batch,count,skipped,groups,location,final=events.get_nowait()
            except queue.Empty:return True
            q=self.search.get_text().casefold()
            new=[]
            for e,gid in batch:
                if gid:self.scan_groups[e[0]]=gid
                self.items.append(e)
                if not q or q in str(e[0]).casefold():new.append(e)
            if new:
                start=len(self.display);self.display.extend(new)
                self.store.splice(start,0,[e[0].name for e in new])
            self.scan_note=(final or 'Scanning '+location)+f' · {count:,} checked'
            if self.place=='Duplicates':self.scan_note+=f' · {groups:,} groups'
            if skipped:self.scan_note+=f' · {skipped:,} skipped'
            if final:
                self.scan_timer=0;self.scan_cancel=None;self.loading=False
                self.stop_button.set_visible(False);self.sort.set_sensitive(True)
                if not self.selection.get_selection().get_size() and self.sc.get_vadjustment().get_value()==0:
                    self.render()
                else:self.changed(status_only=True)
            else:self.changed(status_only=True)
            return not final
        self.scan_timer=GLib.timeout_add(75,update)
        threading.Thread(target=scan_storage,args=(self.place,roots,cancel,events),
                         name='dinuu-storage',daemon=True).start()
    def load(self,new=False,reveal=None):
        if self.closed:return
        self.stop_scan()
        if self.page_cancel:self.page_cancel.set()
        self.page_cancel=cancel=threading.Event()
        self.scan_groups={};self.scan_note='Starting scan…'
        self.rev+=1;ver=self.rev
        if self.watch:self.watch.cancel();self.watch=None
        if self.monitor_timer:GLib.source_remove(self.monitor_timer);self.monitor_timer=0
        previous=self.place
        self.place=p=self.history[self.index]
        # Phone shares can be several path levels below their displayed parent.
        target=reveal
        if new and target is None and isinstance(previous,Path) and previous!=p:
            if previous.parent==p or previous in PHONE_SHARES.get(p,{}):
                target=previous
        desired_sort='Deleted' if p=='Trash' else 'Modified'
        label_changed=self.sort.get_model().get_string(0)!=desired_sort
        if label_changed:
            self.setting=True
            self.sort.get_model().splice(0,1,[desired_sort])
            self.setting=False
        self.title.set_text('Recent files' if p=='Workspace' else basename(p));self.title.set_tooltip_text(str(p))
        if new:
            if self.pending:GLib.source_remove(self.pending);self.pending=0
            self.setting=True;self.search.set_text('');self.search.set_visible(False);self.setting=False
        if new or label_changed:
            self.apply_sort(self.w.settings.get(self.sort_key(),2 if p in SCAN_VIEWS else 0))
        phone=phone_label(p)
        hidden=self.hidden
        root=PHONE_ROOTS.get(phone)
        self.phone_retry=False
        self.phone_epoch=PHONE_MOUNTS.get(root)
        key=(p,hidden,self.phone_epoch)
        cached=PHONE_PAGES.get(key) if phone and new and not PHONE_SHARES.get(p) else None
        if cached and time.monotonic()-cached[0]>20:cached=None
        if cached and key[2] and sshfs_mount_id(root)!=key[2]:cached=None
        self.error=None;self.loading=True
        keep_scroll=not new and p==previous and p not in SCAN_VIEWS and bool(self.items)
        if not cached and not keep_scroll:self.items=[];self.render()
        if self.w.pane==self:self.w.sync()
        if p in SCAN_VIEWS:
            if self.grid:self.grid=False;self.build_view()
            self.start_scan()
            return
        def done(data,error):
            if self.closed or self.rev!=ver:return
            self.loading=False;self.error=error;self.items=data or []
            if phone and data and not error and not cached and len(data)<=5000:
                PHONE_PAGES.pop(key,None)
                if len(PHONE_PAGES)>=10:PHONE_PAGES.pop(next(iter(PHONE_PAGES)))
                PHONE_PAGES[key]=(time.monotonic(),data)
            if new:
                sample=self.items[:40] if self.w.settings['view']=='adaptive' else []
                media=sum(not e[1] and mime(e[0]).startswith(('image/','video/')) for e in sample)
                desired=self.user_mode if self.user_mode is not None else (p=='Trash' or isinstance(p,Path) and (self.w.settings['view']=='grid' or media>0 and media*2>=len(sample)))
                if self.grid!=desired:self.grid=desired;self.build_view()
            self.render(keep_scroll=keep_scroll)
            if target is not None:
                index=next((i for i,e in enumerate(self.display) if e[0]==target),None)
                if index is not None:
                    self.anchor=index
                    self.selection.select_item(index,True)
                    self.view.scroll_to(index,Gtk.ListScrollFlags.NONE,None)
                elif reveal is not None:self.w.tell('Folder is hidden or unavailable')
            if (isinstance(p,Path) or p=='Trash') and not error and not phone:
                try:
                    self.watch=(Gio.File.new_for_uri("trash:///") if p=="Trash" else Gio.File.new_for_path(str(p))).monitor_directory(Gio.FileMonitorFlags.NONE,None)
                    self.watch.connect('changed',self.on_change)
                except GLib.Error:pass
        if cached:
            done(cached[1],None)
            self.status.set_text(self.status.get_text()+'   ·   Recent list · F5 to refresh')
        else:async_task(lambda:[] if cancel.is_set() else read_page(p,hidden,cancel),done)
    def on_change(self,*_):
        if self.closed or self.monitor_timer:return
        def changed():
            self.monitor_timer=0
            if not self.closed and self.place=='Trash':self.load()
            elif not self.closed and not self.items and not self.loading:self.load()
            elif not self.closed:self.status.set_text('Folder changed   ·   F5 to refresh')
        self.monitor_timer=GLib.timeout_add(500,changed)
    def close(self):
        if self.page_cancel:self.page_cancel.set()
        self.closed=True;self.end_sweep();self.stop_scan()
        if self.zoom_tick:self.remove_tick_callback(self.zoom_tick);self.zoom_tick=0
        self.icon_queue.clear()
        if self.icon_timer:GLib.source_remove(self.icon_timer);self.icon_timer=0
        self.bound_lines.clear()
        if self.watch:self.watch.cancel()
        if self.pending:GLib.source_remove(self.pending)
        if self.monitor_timer:GLib.source_remove(self.monitor_timer)

ARCHIVE_SUFFIXES=('.zip','.7z','.rar','.tar','.tgz','.gz','.xz','.bz2','.zst','.tbz2','.txz','.jar','.iso','.cab','.lz','.lzma','.ar','.cpio','.tar.lz4')

def reader_module():
    import importlib.util
    key='dinuu_reader'
    if key not in sys.modules:
        spec=importlib.util.spec_from_file_location(key,ICON.with_name('reader.py'))
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[key]=module
    return sys.modules[key]

def clear_memory_caches():
    for fn in (local_entry,mime,themed_file_icon,thumb,cached_folder_style):
        fn.cache_clear()
    PHONE_PAGES.clear()
    return True

def readable(path):
    return isinstance(path,Path) and path.suffix.lower() in ('.pdf','.jpeg','.jpg','.png','.bmp','.tiff','.tif','.gif','.webp','.ico')

class Dinuu(Gtk.ApplicationWindow):
    def __init__(self,app,initial='Workspace'):
        super().__init__(application=app,title="Dinuu",icon_name=APPID)
        self.set_default_size(1250,800);self.settings={'accent':'Iris','confirm_trash':True,**files_defaults(),**read_settings()}
        self.park_timer=0;self.expiring=False;self.recheck=False
        self.zoom_save=0
        self.tabs=[];self.pane=None;self.tab=None;self.video=None;self.job=False;self.checking_delete=False
        self.local_drag=None
        self.drive_window=None;self.drive_clip=None
        self.clip=[];self.cut=False;self.preview_id=0;self.notice=0
        self.pins=[Path(p) for p in self.settings.get('pins',[]) if isinstance(p,str) and p.startswith('/')]
        self.palette=Gtk.CssProvider();Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),self.palette,800)
        self.theme_btn=self.theme_button()
        self.style()
        self.connect('close-request',self.closing)
        header=Gtk.HeaderBar();self.set_titlebar(header)
        brand=box(gap=9);brand.append(Gtk.Image.new_from_file(str(ICON)));brand.get_first_child().set_pixel_size(32)
        # The title widget competes for horizontal space with the start box.
        # Keep the brand at its natural width so long paths cannot shift Back.
        self.brand_name=Gtk.Label(label='Dinuu')
        self.brand_name.add_css_class('title2')
        brand.append(self.brand_name);brand.set_margin_end(8);header.pack_start(brand)
        self.nav_slot=box();self.view_slot=box();self.status_slot=box()
        self.nav_slot.set_spacing(2)
        self.back=tool('go-previous','Back   Alt+Left',lambda:self.pane.move(-1))
        self.next=tool('go-next','Forward   Alt+Right',lambda:self.pane.move(1))
        for b in (self.back,self.next):
            b.set_size_request(32,-1)
            self.nav_slot.append(b)
        header.pack_start(self.nav_slot)
        self.up=tool('go-up','Parent   Alt+Up',self.parent)
        self.refresh_btn=tool('view-refresh','Refresh   F5',self.refresh)
        for b in [self.up,self.refresh_btn]:header.pack_start(b)
        self.build_pathbar(header)
        self.preview_btn=tool('builder-view-left-pane','Preview',self.toggle_preview)
        self.preview_btn.set_tooltip_text('Show or hide preview   F4')
        self.split_btn=tool('view-dual','Split view   F3',self.split)
        self.pin_btn=tool('starred','Pin or unpin current folder',self.pin)
        self.hamburger=tool('open-menu','Main menu',lambda:self.main_menu(self.hamburger))
        self.search_btn=tool('system-search','Search this folder   Ctrl+F',self.toggle_search)
        self.selection_btn=tool('view-more','Selection menu   Shift+F10',lambda:self.menu(self.selection_btn,5,20))
        self.add_tab_btn=tool('list-add','New tab   Ctrl+T',self.new_tab)
        header.pack_start(self.add_tab_btn)
        for b in [self.hamburger,self.theme_btn,self.split_btn,self.preview_btn,self.view_slot,self.search_btn,self.pin_btn]:header.pack_end(b)
        root=box();self.set_child(root)
        self.side_drag=None;self.side_marker=None;self.side_scroll=0
        self.sidebar=box(True,3);self.sidebar.add_css_class('side')
        ss=Gtk.ScrolledWindow();ss.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC);ss.set_child(self.sidebar)
        self.sidebar.set_size_request(196,-1);root.append(ss)
        click=Gtk.GestureClick(button=1)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect('pressed',self.sidebar_press);self.sidebar.add_controller(click)
        self.build_side()
        main=pad(box(True,3),4);main.set_margin_end(8);main.set_hexpand(True);root.append(main)
        self.tabbar=box(gap=4);self.tabbar.add_css_class("toolbar");main.append(self.tabbar)
        self.quick=box(True,5);main.append(self.quick)
        self.quick.set_tooltip_text('Quick access')
        tiles=box(gap=4);tiles.set_homogeneous(True);self.quick.append(tiles)
        for name,path,color,glyph in QUICK:
            b=Gtk.Button();b.add_css_class('tile');b.set_tooltip_text(str(path))
            card=box(gap=6);card.set_halign(Gtk.Align.CENTER);i=folder(color,glyph);i.set_pixel_size(30);card.append(i)
            txt=label(name);txt.set_xalign(.5);card.append(txt);b.set_child(card)
            b.connect('clicked',lambda _,p=path:self.pane.go(p));tiles.append(b)
        stage=Gtk.Overlay(vexpand=True);main.append(stage)
        mid=box(gap=11);mid.set_vexpand(True);stage.set_child(mid)
        self.message=label('','notice');self.message.set_visible(False)
        self.message.set_halign(Gtk.Align.CENTER);self.message.set_valign(Gtk.Align.END)
        self.message.set_margin_bottom(10);self.message.set_can_target(False);stage.add_overlay(self.message)
        self.deck=Gtk.Stack(hexpand=True,vexpand=True);self.deck.set_hhomogeneous(False);self.deck.set_vhomogeneous(False);mid.append(self.deck)
        self.panel=Gtk.Overlay(hexpand=False);self.panel.add_css_class('panel');mid.append(self.panel)
        self.panel.set_child(Gtk.Box(width_request=306,height_request=246))
        preview=pad(box(True,9),14);self.panel.add_overlay(preview);self.panel.set_clip_overlay(preview,True)
        def resize(*_):
            width=max(272,min(410,round(self.get_width()*.255)))
            self.panel.get_child().set_size_request(width,246)
            self.layout_footer()
        def watch_layout(*_):
            if not hasattr(self,'layout_handler'):
                self.layout_handler=self.get_surface().connect('layout',resize)
        self.connect('map',watch_layout)
        preview.append(label('Preview','title2'))
        self.stage_area=Gtk.Overlay(vexpand=True,hexpand=True)
        self.stage_area.set_child(Gtk.Box(height_request=92))
        self.viewer=box(True)
        self.stage_area.add_overlay(self.viewer);self.stage_area.set_clip_overlay(self.viewer,True)
        self.viewer.set_overflow(Gtk.Overflow.HIDDEN);self.stage_area.add_css_class('dim')
        preview.append(self.stage_area)
        self.name=label('','title2');self.name.set_max_width_chars(24);preview.append(self.name)
        self.meta=label('','muted');preview.append(self.meta)
        self.path=label('','muted');self.path.set_max_width_chars(27);preview.append(self.path)
        buttons=box(gap=8);preview.append(buttons)
        self.open_btn=button('Open',self.open_selected,'document-open','primary')
        self.copy=button('Copy path',self.copy_path,'edit-copy');buttons.append(self.open_btn);buttons.append(self.copy)
        tools=box(gap=3);tools.set_css_classes(['toolbar','footbar']);main.append(tools)
        self.commands={}
        for name,sym,fn in [('New folder   Ctrl+Shift+N','folder-new',self.mkdir),('Cut   Ctrl+X','edit-cut',lambda:self.stage(True)),('Copy   Ctrl+C','edit-copy',lambda:self.stage(False)),('Paste   Ctrl+V','edit-paste',self.paste),('Rename   F2','document-edit',self.rename),('Move to Trash   Del','user-trash',self.remove)]:
            b=tool(sym,name,fn);self.commands[name.split('   ')[0]]=b;tools.append(b)
        tools.append(self.selection_btn)
        self.status_slot.set_hexpand(True);tools.append(self.status_slot)
        self.cliptext=label('','accent');tools.append(self.cliptext)
        self.cliptext.set_max_width_chars(24)
        self.terminal=tool('utilities-terminal','Terminal',lambda:self.launch('gnome-terminal'));tools.append(self.terminal)
        self.code=tool('applications-development','VS Code',lambda:self.launch('code'));tools.append(self.code)
        self.trash_btn=tool('user-trash','Trash',self.open_trash);tools.append(self.trash_btn)
        self.undo_btn=button('Restore',self.restore,'edit-undo');tools.append(self.undo_btn)
        self.erase_btn=button('Delete permanently…',self.remove,'edit-delete');tools.append(self.erase_btn)
        self.empty_btn=button('Empty Trash…',self.empty_trash,'user-trash');tools.append(self.empty_btn)
        self.storage=box(gap=5)
        self.drive_slot=box();tools.append(self.drive_slot)
        self.drive_menu=Gtk.MenuButton(icon_name='drive-harddisk-symbolic',tooltip_text='Drives and free space')
        self.drive_pop=Gtk.Popover();self.drive_menu.set_popover(self.drive_pop);tools.append(self.drive_menu)
        drives=self.storage;drives.set_homogeneous(True);self.bars=[]
        for (name,p),color in zip(DRIVES,['blue','amber','purple','teal']):
            b=Gtk.Button();b.add_css_class('drive');c=box(True,3);b.set_child(c)
            t=box(gap=5);t.append(icon('drive-harddisk',14));t.append(label(name,'mini',True));c.append(t)
            bar=Gtk.ProgressBar();bar.add_css_class(color);c.append(bar)
            b.set_sensitive(False);amount=label('…','muted');t.append(amount);drives.append(b);self.bars.append((p,b,bar,amount))
            b.connect('clicked',lambda _,p=p:self.pane.go(p))
        key=Gtk.EventControllerKey();key.connect('key-pressed',self.key);self.add_controller(key)
        capture=Gtk.EventControllerKey()
        capture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        capture.connect('key-pressed',self.quick_type);self.add_controller(capture)
        mouse=Gtk.GestureClick(button=0)
        def nav(gesture,*_):
            if self.settings['extra_buttons']:
                btn=gesture.get_current_button()
                if btn==self.settings['back_button']:self.pane.move(-1)
                elif btn==self.settings['forward_button']:self.pane.move(1)
        mouse.connect('pressed',nav);self.add_controller(mouse)
        # Keep the outer left margin inside the draggable file surface.
        main.set_margin_start(0)
        for child in main:
            if child!=stage:child.set_margin_start(16)
        self.disk_busy=False
        self.new_tab(initial);self.disks()
        self.timer=GLib.timeout_add_seconds(45,self.disks)
        self.probing=set()
        self.retry_at={}
        self.phone_timer=GLib.timeout_add_seconds(10,self.monitor_phones)

    def monitor_phones(self):
        if self.job or self.checking_delete or TRANSFERS.is_set():return True
        names={phone_label(p.place) for page in self.tabs for p in page}
        for name in names-{None}:
            device=self.settings.get('phone_devices',{}).get(name)
            if device and device not in self.probing and time.monotonic()>=self.retry_at.get(device,0):
                self.probe_phone(name,device,PHONE_ROOTS[name])
        return True

    def probe_phone(self,name,device,root):
        self.probing.add(device)
        def panes():
            return [p for page in self.tabs for p in page if not p.closed and phone_label(p.place)==name]
        recover=any(p.phone_retry for p in panes())
        def done(epoch,error):
            self.probing.discard(device)
            if self.job or self.checking_delete or TRANSFERS.is_set():return
            if PHONE_ROOTS.get(name)!=root or self.settings.get('phone_devices',{}).get(name)!=device:return
            if error:
                self.retry_at[device]=time.monotonic()+(9 if error=='Phone offline' else 55)
            else:self.retry_at.pop(device,None)
            if error or recover:
                for key in list(PHONE_PAGES):
                    if key[0].is_relative_to(root):PHONE_PAGES.pop(key,None)
            for p in panes():
                if error:
                    message=error+' · retrying automatically…'
                    if p.error==message:continue
                    if p.page_cancel:p.page_cancel.set()
                    p.phone_retry=True;p.rev+=1;p.loading=False;p.items=[];p.error=message;p.render()
                elif p.phone_retry or p.phone_epoch!=epoch or (p.error and 'disconnected' in p.error):
                    p.load()
        async_task(lambda:check_phone(device,root,recover),done)

    def theme_button(self):
        b=Gtk.Button()
        b.set_css_classes(['flat','compact'])
        b.connect('clicked',lambda *_:self.toggle_theme())
        self.theme_icon(b)
        return b
    def theme_icon(self,b):
        light=self.settings.get('theme')=='light'
        b.set_icon_name('weather-clear-night-symbolic' if light else 'weather-clear-symbolic')
        b.set_tooltip_text('Switch to dark mode' if light else 'Switch to light mode')
    def toggle_theme(self):
        theme='dark' if self.settings.get('theme')=='light' else 'light'
        self.settings['theme']=theme
        self.save(theme_changed=True)
        for win in self.get_application().get_windows():
            if isinstance(win,Dinuu):
                win.settings['theme']=theme
                win.style()
    def style(self):
        light=self.settings.get('theme')=='light'
        Gtk.Settings.get_default().set_property('gtk-application-prefer-dark-theme',not light)
        self.theme_icon(self.theme_btn)
        if self.drive_window:self.theme_icon(self.drive_window.theme_btn)
        colors={'Iris':('#6953ce','#403961','#b5a5ff'),'Ocean':('#147790','#1f4755','#68d6ea'),'Ember':('#b94d23','#5b3526','#ffac77')}
        a,b,c=colors.get(self.settings.get('accent'),colors['Iris'])
        css=(BASE_CSS+(LIGHT_CSS if light else '')).replace('#6953ce',a).replace('#403961',b).replace('#413963',b).replace('#b5a5ff',c).replace('#7961df',a)
        self.palette.load_from_data(css.encode())
    def remember_sort(self,key,mode):
        self.settings[key]=mode
        self.save(sort_key=key)
        for window in self.get_application().get_windows():
            if not isinstance(window,Dinuu):continue
            window.settings[key]=mode
            for page in window.tabs:
                for pane in page:
                    if not pane.closed and pane.sort_key()==key and pane.mode!=mode:
                        pane.apply_sort(mode)
                        pane.render()
    def defer_zoom_save(self):
        if self.zoom_save:GLib.source_remove(self.zoom_save)
        def flush():
            self.zoom_save=0
            self.save()
            return False
        self.zoom_save=GLib.timeout_add(350,flush)
    def save(self,sort_key=None,*,pins_changed=False,order_key=None,theme_changed=False):
        if self.zoom_save:GLib.source_remove(self.zoom_save);self.zoom_save=0
        if TEST:return True
        # A separate phone window may have changed the saved order.
        for key,value in read_settings().items():
            if key=='theme' and not theme_changed:self.settings[key]=value
            if key=='pins' and not pins_changed:self.settings[key]=value
            if key in ('pinned_order','smart_order') and key!=order_key:self.settings[key]=value
            if key!=sort_key and (key=='sort' or key.startswith('sort:')):
                self.settings[key]=value
        if pins_changed:self.settings['pins']=[str(p) for p in self.pins]
        try:
            CONFIG.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if CONFIG.parent.resolve()!=CONFIG.parent:raise ValueError('Preferences folder unavailable')
            tmp=CONFIG.with_suffix('.tmp')
            with tmp.open('x') as f:json.dump(self.settings,f)
            tmp.replace(CONFIG)
            return True
        except (OSError,ValueError) as e:self.tell(str(e));return False
    def sidebar_press(self,gesture,n,x,y):
        if not gesture.get_current_event_state()&Gdk.ModifierType.CONTROL_MASK:return
        button=self.sidebar.pick(x,y,Gtk.PickFlags.DEFAULT)
        while button and button!=self.sidebar and not hasattr(button,'sidebar_path'):button=button.get_parent()
        path=getattr(button,'sidebar_path',None)
        if not path:return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.pane.go(path.parent,reveal=path)
    def phone_dialog(self,name,choose=False):
        pane=self.pane
        dialog=Gtk.Window(transient_for=self,modal=True,title=name,default_width=470,resizable=False)
        body=pad(box(True,13),20);dialog.set_child(body)
        title=box(gap=10);title.append(icon('phone',28));title.append(label(name,'title1',True));body.append(title)
        def info(text):
            w=Gtk.Label(label=text,xalign=0,wrap=True,max_width_chars=50)
            body.append(w);return w
        status=info('Looking for paired phones…')
        devices=box(True,5);body.append(devices)
        body.append(Gtk.Separator())
        info('1. Connect your phone to the same router as this PC. Ethernet on the PC is fine.')
        info('2. Open KDE Connect on both devices. Request pairing on Android and accept on this PC.')
        info('3. On Android, open Plugin settings → Filesystem expose → Add storage location. Allow the folders you want to browse.')
        hint=info('');hint.add_css_class('accent')
        async_task(pairing_hint,lambda text,err:hint.set_text(text or '') if active else None)
        row=box(gap=8);body.append(row)
        def settings():
            try:subprocess.Popen(['kdeconnect-settings'])
            except OSError:status.set_text('KDE Connect settings unavailable.')
        def closed(*_):
            nonlocal active,retry
            if retry:GLib.source_remove(retry);retry=0
            active=False
            return False
        active=True;retry=0
        dialog.set_destroy_with_parent(True)
        dialog.connect('close-request',closed)
        def cancel():closed();dialog.destroy()
        def connect(device):
            status.set_text('Connecting to shared folders…')
            devices.set_sensitive(False);refresh.set_sensitive(False)
            def ready(root,err):
                nonlocal retry
                if not active or not dialog.get_visible():return
                devices.set_sensitive(True);refresh.set_sensitive(True)
                if err:
                    if not choose and self.settings.get('phone_devices',{}).get(name)==device:
                        retry=GLib.timeout_add_seconds(45,retry_known)
                        err+=' · Retrying automatically…'
                    status.set_text(err);return
                if pane.closed or pane!=self.pane:cancel();return
                bindings=self.settings.setdefault('phone_devices',{})
                bindings[name]=device
                PHONE_ROOTS[name]=root
                self.save();cancel();pane.go(root)
            async_task(lambda:connect_storage(device),ready)
        def retry_known():
            nonlocal retry
            retry=0
            if active and dialog.get_visible() and refresh.get_sensitive():update()
            return False
        def update():
            nonlocal retry
            if retry:GLib.source_remove(retry);retry=0
            clear(devices);refresh.set_sensitive(False)
            status.set_text('Looking for paired phones…')
            def found(data,err):
                nonlocal choose,retry
                if not active:return
                refresh.set_sensitive(True)
                if err:status.set_text(err);return
                bindings=self.settings.get('phone_devices',{})
                known=bindings.get(name)
                if known and known in data and not choose:
                    connect(known);return
                if known and not choose:
                    status.set_text(name+' offline · retrying automatically…')
                    async_task(discover_phones,lambda *_:None)
                    retry=GLib.timeout_add_seconds(10,retry_known)
                    return
                if not data:status.set_text('No paired phones online. Complete the steps below, then refresh.');return
                status.set_text('Select the paired device for '+name+'.')
                for device,nickname in data.items():
                    other=next((n for n,d in bindings.items() if d==device and n!=name),None)
                    caption=nickname+'   ·   '+device[-6:]+('   ·   '+other if other else '')
                    b=button(caption,lambda d=device:connect(d),'phone','flat')
                    b.set_sensitive(not other);devices.append(b)
                if known:
                    def forget():
                        if self.job:status.set_text('Finish file operations first.');return
                        bindings.pop(name,None);self.save();update()
                    devices.append(button('Forget shortcut assignment',forget,'edit-clear','flat'))
            async_task(available_phones,found)
        row.append(button('KDE Connect',settings,'preferences-system'))
        row.append(label('',expand=True));row.append(button('Close',cancel))
        refresh=button('Refresh',update,'view-refresh','primary');row.append(refresh)
        dialog.present();update()
    def location_menu(self,gesture,n,x,y,place):
        widget=gesture.get_widget()
        pop=Gtk.Popover();pop.set_parent(widget)
        body=pad(box(True,3),5);pop.set_child(body)
        def action(where):
            pop.popdown()
            if place in PHONES:
                if where=='choose':self.phone_dialog(place,True);return
                if where=='tab':self.new_tab();window=self
                else:window=self.new_window()
                window.phone_dialog(place)
            elif where=='tab':self.new_tab(place)
            else:self.new_window(place)
        body.append(button('Open in New Tab',lambda:action('tab'),'tab-new','flat'))
        body.append(button('Open in New Window',lambda:action('window'),'window-new','flat'))
        if place in PHONES:body.append(button('Choose device',lambda:action('choose'),'phone','flat'))
        pop.connect('closed',lambda p:GLib.idle_add(p.unparent));pop.popup()
    def stop_side_scroll(self,*_):
        if self.side_scroll:
            GLib.source_remove(self.side_scroll)
            self.side_scroll=0
        self.clear_side_marker()
    def clear_side_marker(self,*_):
        if self.side_marker:
            row,style=self.side_marker
            row.remove_css_class(style)
            self.side_marker=None
    def begin_side_drag(self,source,drag,key):
        row=source.get_widget()
        self.side_drag=(drag,key,row)
        ghost=pad(label(row.get_child().get_last_child().get_text(),'mini'),8)
        ghost.add_css_class('panel')
        Gtk.DragIcon.set_child(Gtk.DragIcon.get_for_drag(drag),ghost)
    def end_side_drag(self,*_):
        self.stop_side_scroll()
        self.side_drag=None
    def side_accept(self,target,drop,key):
        return bool(self.side_drag and self.side_drag[:2]==(drop.get_drag(),key))
    def side_motion(self,target,x,y,key):
        if not self.side_drag or self.side_drag[1]!=key:return Gdk.DragAction(0)
        group=target.get_widget()
        adj=self.sidebar.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
        offset=group.get_allocation().y
        cursor=y+offset-adj.get_value()
        height=adj.get_page_size()
        self.side_speed=max(-16,min(16,(max(0,cursor-height+44)-max(0,44-cursor))*.4))
        if self.side_speed and not self.side_scroll:
            def scroll():
                if not self.side_drag or not self.side_speed:
                    self.side_scroll=0
                    return False
                top=group.get_allocation().y
                lower=max(0,top-12)
                upper=min(adj.get_upper(),top+group.get_height()+12)-height
                old=adj.get_value()
                dest=old+self.side_speed
                if self.side_speed<0:dest=min(old,max(lower,dest))
                else:dest=max(old,min(upper,dest))
                if dest==old:
                    self.side_scroll=0
                    return False
                adj.set_value(dest)
                self.mark_side_position(key,self.side_cursor+adj.get_value()-top)
                return True
            self.side_scroll=GLib.timeout_add(25,scroll)
        self.side_cursor=cursor
        self.mark_side_position(key,y)
        return Gdk.DragAction.MOVE
    def mark_side_position(self,key,y):
        rows=self.side_rows[key]
        index=len(rows)
        for i,row in enumerate(rows):
            rect=row.get_allocation()
            if y<rect.y+rect.height/2:
                index=i;break
        marker=(rows[index],'insert-before') if index<len(rows) else (rows[-1],'insert-after')
        if marker!=self.side_marker:
            self.clear_side_marker()
            self.side_marker=marker
            marker[0].add_css_class(marker[1])
    def side_drop(self,target,value,x,y,key):
        if not self.side_accept(target,target.get_current_drop(),key):return False
        self.side_motion(target,x,y,key)
        row,style=self.side_marker
        self.stop_side_scroll()
        rows=self.side_rows[key]
        source=self.side_drag[2]
        if source not in rows:return False
        index=rows.index(row)+(style=='insert-after')
        ordered=rows.copy()
        if ordered.index(source)<index:index-=1
        ordered.remove(source);ordered.insert(index,source)
        if ordered==rows:return True
        order=[b.side_id for b in ordered]
        previous=self.settings.get(key,[])
        self.settings[key]=order
        if not self.save(order_key=key):
            self.settings[key]=previous
            return False
        for window in self.get_application().get_windows():
            if isinstance(window,Dinuu):
                window.settings[key]=order
                window.apply_side_order(key)
        return True
    def apply_side_order(self,key):
        order=self.settings.get(key,[])
        if not isinstance(order,list):return
        rank={name:i for i,name in enumerate(order) if isinstance(name,str)}
        rows=self.side_rows[key]
        rows.sort(key=lambda row:rank.get(row.side_id,len(order)))
        group=rows[0].get_parent()
        prev=group.get_first_child()
        for row in rows:
            if row.get_prev_sibling()!=prev:group.reorder_child_after(row,prev)
            prev=row
    def build_side(self):
        self.end_side_drag()
        self.side_rows={}
        clear(self.sidebar);self.places={}
        for section,rows in [('BROWSE',[('Workspace','user-home','Workspace'),('Home','folder',HOME),('Documents','folder-documents',HOME/'Documents'),('Downloads','folder-download',DL),('Screenshots','camera-photo',HOME/'Screenshots'),('Videos','folder-videos',HOME/'Videos'),('Trash','user-trash','Trash')]),('PINNED',[('Coding Projects','folder',PROJECT),('Pictures','folder',HOME/'Pictures'),('Music','folder',HOME/'Music')]+[(basename(d),'starred',d) for d in self.pins]),('SMART VIEWS',[(name,'phone',name) for name in PHONES]+[('Large files','drive-harddisk','Large files'),('This week','document-open-recent','This week'),('Duplicates','edit-copy','Duplicates')])]:
            group=self.sidebar
            h=pad(label(section,'cap'),11)
            key={'PINNED':'pinned_order','SMART VIEWS':'smart_order'}.get(section)
            if key:
                group=box(True,3)
                self.sidebar.append(group)
                self.side_rows[key]=[]
                target=Gtk.DropTarget.new(str,Gdk.DragAction.MOVE)
                target.connect('accept',self.side_accept,key)
                target.connect('enter',self.side_motion,key)
                target.connect('motion',self.side_motion,key)
                target.connect('leave',self.stop_side_scroll)
                target.connect('drop',self.side_drop,key)
                group.add_controller(target)
                h.set_tooltip_text('Drag shortcuts up or down to reorder')
            if section=='PINNED':
                self.pin_area=group
                h.set_tooltip_text('Drop folders here to pin shortcuts')
                drop=Gtk.DropTarget.new(Gdk.FileList,Gdk.DragAction.COPY)
                def enter(target,x,y):
                    target.get_widget().add_css_class('pin-drop')
                    return Gdk.DragAction.COPY
                drop.connect('enter',enter)
                drop.connect('leave',lambda target:target.get_widget().remove_css_class('pin-drop'))
                drop.connect('drop',self.drop_pins)
                group.add_controller(drop)
            group.append(h)
            for name,sym,d in rows:
                action=(lambda n=d:self.phone_dialog(n)) if d in PHONES else (lambda p=d:self.pane.go(p))
                b=button(name,action,sym,'place');b.set_margin_start(7);b.set_margin_end(7)
                b.get_child().get_last_child().set_max_width_chars(20)
                choose=Gtk.GestureClick(button=3)
                choose.connect('pressed',self.location_menu,d);b.add_controller(choose)
                if d in PHONES:
                    b.set_tooltip_text('Browse shared folders · Right-click for options')
                elif isinstance(d,Path):
                    b.sidebar_path=d
                    b.set_tooltip_text(f'{d}\nCtrl + click to select in parent folder')
                else:b.set_tooltip_text(str(d))
                group.append(b);self.places[d]=b
                if d=='Workspace':
                    self.notebook_btn=button('Notebook',self.open_notebook,'accessories-text-editor','place')
                    self.notebook_btn.set_margin_start(7);self.notebook_btn.set_margin_end(7)
                    self.notebook_btn.set_tooltip_text('Notes, weekly goals, tasks and alarms   Ctrl+Shift+J')
                    group.append(self.notebook_btn)
                if key:
                    b.side_id=str(d)
                    self.side_rows[key].append(b)
                    source=Gtk.DragSource(actions=Gdk.DragAction.MOVE,button=1)
                    source.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                    source.set_content(Gdk.ContentProvider.new_for_value('Dinuu sidebar shortcut'))
                    source.connect('drag-begin',self.begin_side_drag,key)
                    source.connect('drag-end',self.end_side_drag)
                    b.add_controller(source)
            if section=='BROWSE':
                self.sidebar.append(pad(label('CLOUD STORAGE','cap'),10))
                self.drive_btn=button('Google Drive',self.open_drive,'folder-remote','place')
                self.drive_btn.set_margin_start(7);self.drive_btn.set_margin_end(7)
                self.drive_btn.set_tooltip_text('Browse Google Drive · Drop to upload to the active Drive folder')
                upload=Gtk.DropTarget.new(Gdk.FileList,Gdk.DragAction.COPY)
                upload.connect('drop',self.drive_upload_drop)
                self.drive_btn.add_controller(upload);self.sidebar.append(self.drive_btn)
            if key:self.apply_side_order(key)
        self.sidebar.append(pad(button('Ubuntu Files',self.nautilus,'folder-open','flat'),8))
    def open_drive(self,paths=None):
        if not self.drive_window:
            import importlib.util
            spec=importlib.util.spec_from_file_location('dinuu_drive',ICON.with_name('drive.py'))
            module=importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(module)
                self.drive_window=module.DriveWindow(self,sys.modules[__name__])
            except (ImportError,OSError) as ex:
                self.tell('Drive unavailable: '+str(ex));return False
        win=self.drive_window
        win.present()
        if paths:win.offer_upload(paths)
        return True

    def drive_upload_drop(self,controller,files,x,y):
        paths=[f.get_path() for f in files.get_files()]
        return bool(paths and all(paths) and self.open_drive([Path(p) for p in paths]))

    def open_notebook(self):
        module=ICON.with_name('notebook.py')
        if not module.is_file():self.tell('Notebook is missing.');return
        try:subprocess.Popen(['/usr/bin/python3','-I',str(module)],cwd=HOME,start_new_session=True)
        except OSError as ex:self.tell(str(ex))
    def disks(self):
        if self.disk_busy:return True
        self.disk_busy=True
        def inspect_drives():
            stats=[]
            for _,path in DRIVES:
                try:stats.append(shutil.disk_usage(path) if path.is_mount() else None)
                except OSError:stats.append(None)
            return stats
        def update(stats,error):
            self.disk_busy=False
            if error or not self.get_application():return
            for (path,b,bar,amount),d in zip(self.bars,stats):
                b.set_sensitive(bool(d and d.total))
                if d and d.total:
                    bar.set_fraction(d.used/d.total)
                    amount.set_text(f'{d.free/1e9:.1f} GB free')
                    b.set_tooltip_text(f'{path}\n{d.free/1e9:.1f} GB free of {d.total/1e9:.1f} GB')
                else:
                    bar.set_fraction(0);amount.set_text('Offline');b.set_tooltip_text(str(path))
        async_task(inspect_drives,update)
        return True
    def refresh(self):
        PHONE_PAGES.clear()
        self.pane.load();self.disks()
    def tell(self,text):
        if self.notice:GLib.source_remove(self.notice)
        self.message.set_text(text);self.message.set_tooltip_text(text);self.message.set_visible(True)
        def hide():self.message.hide();self.notice=0
        self.notice=GLib.timeout_add(5200,hide)
    def drop_pins(self,target,files,x,y):
        target.get_widget().remove_css_class('pin-drop')
        paths=[f.get_path() for f in files.get_files()]
        if not paths:return False
        def check():
            folders=[]
            for raw in paths:
                if not raw:continue
                path=Path(os.path.normpath(raw))
                if not path.is_absolute() or phone_label(path):continue
                try:
                    if path.is_dir():folders.append(path)
                except OSError:continue
            return folders
        def ready(folders,error):
            if not self.get_visible():return
            if not folders:self.tell('Drop local folders here to pin them.');return
            self.change_pins(folders,skipped=len(paths)-len(folders))
        async_task(check,ready)
        return True
    def change_pins(self,paths,remove=False,skipped=0):
        previous=self.pins
        stored=read_settings().get('pins')
        pins=dict.fromkeys(Path(v) for v in stored if isinstance(v,str) and v.startswith('/')) if isinstance(stored,list) else dict.fromkeys(previous)
        before=len(pins)
        fixed=self.places.keys()-set(previous)
        for path in paths:
            if remove:pins.pop(path,None)
            elif path not in fixed:pins[path]=None
        count=abs(len(pins)-before)
        if not count and list(pins)==previous:
            self.tell('Already in sidebar');return
        self.pins=list(pins)
        old_order=self.settings.get('pinned_order',[])
        if remove:self.settings['pinned_order']=[v for v in old_order if v not in {str(d) for d in paths}]
        if count and not self.save(pins_changed=True,order_key='pinned_order' if remove else None):
            self.settings['pinned_order']=old_order
            self.pins=previous;return
        for window in self.get_application().get_windows():
            if isinstance(window,Dinuu):
                window.pins=list(pins)
                window.settings['pinned_order']=self.settings.get('pinned_order',[])
                window.build_side();window.sync()
        if not remove:
            skipped+=len(paths)-count
            self.tell(f'Pinned {count} folder(s)'+(f' · {skipped} skipped' if skipped else ''))
    def pin(self):
        p=self.pane.place
        if isinstance(p,Path):self.change_pins([p],remove=p in self.pins)
    def new_tab(self,place=None):
        if len(self.tabs)>=6:self.tell('Close a tab before opening more.');return
        page=box(gap=12);page.set_homogeneous(True);pane=Pane(self,place or self.pane.place);page.append(pane)
        self.tabs.append(page);self.deck.add_child(page);self.switch(page,refresh=False);pane.load(True)
    def switch(self,page,refresh=True):
        old=getattr(self,'tab',None)
        if old is not None and old!=page:
            for pane in old:pane.stop_scan()
        self.tab=page;self.pane=page.get_first_child();self.deck.set_visible_child(page)
        for pane in page:
            if not pane.zoom_tick and pane.applied_pixels!=pane.pixels():pane.resize_icons()
        if refresh:self.sync()
    def close_tab(self,page):
        if len(self.tabs)==1:return
        i=self.tabs.index(page);self.tabs.remove(page)
        for p in page:p.close()
        if self.tab==page:self.switch(self.tabs[max(0,i-1)])
        self.deck.remove(page);self.sync()
    def split(self):
        left=self.tab.get_first_child()
        if self.tab.get_last_child()!=left:
            other=next(p for p in self.tab if p!=self.pane);other.close();self.tab.remove(other)
        else:
            right=Pane(self,DL if left.place!=DL else HOME);self.tab.append(right);right.load(True)
        self.sync()
    def activate_pane(self,pane):
        if pane!=self.pane and pane.get_parent()==self.tab:
            self.pane=pane;self.sync()
    def toggle_search(self):
        if self.pane.search.get_visible():self.pane.close_search()
        else:self.pane.open_search()
    def layout_footer(self):
        roomy=self.get_width()>=1100
        for b in (self.refresh_btn,self.add_tab_btn,self.split_btn):
            b.set_visible(roomy)
        wide=self.get_width()>=1450
        visible=self.settings.get('storage',True)
        self.drive_slot.set_visible(visible and wide)
        self.drive_menu.set_visible(visible and not wide)
        if getattr(self,'wide_footer',None)==wide:return
        self.wide_footer=wide
        if wide:
            self.drive_menu.popdown();self.drive_pop.set_child(None)
            self.storage.set_orientation(Gtk.Orientation.HORIZONTAL)
            self.drive_slot.append(self.storage)
        else:
            if self.storage.get_parent()==self.drive_slot:self.drive_slot.remove(self.storage)
            self.storage.set_orientation(Gtk.Orientation.VERTICAL)
            self.drive_pop.set_child(self.storage)
    def toggle_preview(self):
        if self.tab.get_first_child()!=self.tab.get_last_child():
            self.tell('Press F3 to exit split view first.');return
        self.settings['preview']=not self.settings.get('preview',True);self.save();self.sync()
    def sync(self):
        p=self.pane;place=p.place;split=self.tab.get_first_child()!=self.tab.get_last_child()
        self.quick.set_visible(place=='Workspace' and not split)
        self.panel.set_visible(not split and self.settings.get('preview',True))
        self.preview_btn.set_sensitive(not split);toggle(self.preview_btn,'active',self.panel.get_visible())
        for b in [self.terminal,self.code,self.trash_btn,*self.commands.values()]:b.set_visible(place!='Trash')
        for b in [self.undo_btn,self.erase_btn,self.empty_btn]:b.set_visible(place=='Trash')
        delete_button=self.commands['Move to Trash']
        delete_button.set_tooltip_text('Delete permanently from phone   Del' if phone_label(place) else 'Move to Trash   Del')
        delete_button.set_visible(place!='Trash' and not PHONE_SHARES.get(place))
        self.layout_footer()
        self.back.set_sensitive(p.index>0)
        self.next.set_sensitive(p.index+1<len(p.history))
        for slot,child in [(self.view_slot,p.line),(self.status_slot,p.status)]:
            if slot.get_first_child()!=child:
                clear(slot);slot.append(child)
        self.tabbar.set_visible(len(self.tabs)>1)
        for pane in self.tab:pane.title.set_visible(split)
        self.up.set_sensitive(isinstance(place,Path) and place!=place.parent)
        self.pin_btn.set_sensitive(isinstance(place,Path));toggle(self.pin_btn,'active',place in self.pins)
        toggle(self.split_btn,'active',split)
        for page in self.tab:toggle(page,'focuspane',split and page==p)
        name=phone_label(place)
        self.show_path(place)
        if name:
            p.title.set_text(basename(place))
            self.up.set_sensitive(place!=PHONE_ROOTS[name]);self.pin_btn.set_sensitive(False)
        for key,b in self.places.items():toggle(b,'active',key==(name or place))
        clear(self.tabbar)
        for page in self.tabs:
            current=page==self.tab;path=page.get_first_child().place
            b=button(basename(path),lambda t=page:self.switch(t),'folder' if isinstance(path,Path) else 'user-home','active' if current else 'flat')
            b.get_child().get_last_child().set_max_width_chars(18)
            b.set_tooltip_text(str(path));self.tabbar.append(b)
            if current and len(self.tabs)>1:self.tabbar.append(tool('window-close','Close tab   Ctrl+W',lambda t=page:self.close_tab(t)))
        self.preview()
    def parent(self):
        if self.pane.place in PHONE_ROOTS.values():return
        for root,shares in PHONE_SHARES.items():
            if self.pane.place in shares:self.pane.go(root);return
        if isinstance(self.pane.place,Path):self.pane.go(self.pane.place.parent)
    def hidden(self):
        if isinstance(self.pane.place,Path):
            self.pane.hidden=not self.pane.hidden;self.pane.load()
            self.tell('Hidden files visible' if self.pane.hidden else 'Hidden files hidden')
        else:self.tell('Open a folder to show hidden files.')
    def build_pathbar(self,header):
        bar=box(gap=2);bar.add_css_class('pathbar')
        header.set_title_widget(bar)
        self.location=Gtk.Stack()
        bar.append(self.location)
        self.crumbs=box(gap=2)
        self.path_scroll=Gtk.ScrolledWindow(min_content_width=130,max_content_width=900,min_content_height=30,
            propagate_natural_width=True,vscrollbar_policy=Gtk.PolicyType.NEVER)
        self.path_scroll.set_child(self.crumbs)
        self.location.add_named(self.path_scroll,'trail')
        self.path_idle=0
        def reveal_end(adj):
            def scroll():
                self.path_idle=0
                adj.set_value(adj.get_upper()-adj.get_page_size())
                return False
            if not self.path_idle:self.path_idle=GLib.idle_add(scroll)
        self.path_scroll.get_hadjustment().connect('changed',reveal_end)
        wheel=Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        def scroll_path(_,dx,dy):
            adj=self.path_scroll.get_hadjustment()
            adj.set_value(adj.get_value()+dy*76)
            return True
        wheel.connect('scroll',scroll_path)
        self.path_scroll.add_controller(wheel)
        self.path_entry=Gtk.Entry(width_chars=12,placeholder_text='Go to folder')
        self.location.add_named(self.path_entry,'edit')
        self.path_entry.connect('activate',self.enter_path)
        focus=Gtk.EventControllerFocus()
        focus.connect('leave',lambda *_:self.location.set_visible_child_name('trail'))
        self.path_entry.add_controller(focus)
        self.path_copy=tool('edit-copy','Copy full folder path',lambda:self.copy_directory(self.directory()))
        bar.append(self.path_copy)
        self.path_owner=None

    def copy_directory(self,path):
        self.get_clipboard().set(str(path))
        self.tell('Folder path copied')

    def show_path(self,place):
        if self.path_owner==(self.pane,place):return
        self.path_owner=(self.pane,place)
        self.location.set_visible_child_name('trail')
        clear(self.crumbs)
        self.path_copy.set_visible(isinstance(place,Path))
        if not isinstance(place,Path):
            b=button(str(place),self.address,'folder','flat')
            b.set_tooltip_text('Go to folder   Ctrl+L');self.crumbs.append(b);return
        phone=phone_label(place)
        if phone:
            base=PHONE_ROOTS[phone];parts=[(phone,base)]
            for share,caption in PHONE_SHARES.get(base,{}).items():
                if place.is_relative_to(share) and share!=base:
                    parts.append((caption,share));base=share;break
        else:
            name,base=next(((n,r) for n,r in DRIVES[1:] if place.is_relative_to(r)),
                           ('Home',HOME) if place.is_relative_to(HOME) else ('Ubuntu',Path('/')))
            parts=[(name,base)]
        for piece in place.relative_to(base).parts:
            base=base/piece;parts.append((piece,base))
        for i,(caption,target) in enumerate(parts):
            if i:self.crumbs.append(label('/','muted'))
            current=target==place
            action=self.address if current else lambda dest=target,child=parts[i+1][1]:self.pane.go(dest,reveal=child)
            b=button(caption,action,'folder' if not i else '','flat')
            text=b.get_child().get_last_child()
            text.set_max_width_chars(30)
            text.set_width_chars(min(12,len(caption)))
            toggle(b,'current',current)
            b.set_tooltip_text(str(target)+'\n'+('Click to edit   Ctrl+L' if current else 'Click to open')+' · Right-click to copy')
            right=Gtk.GestureClick(button=3)
            def copy_segment(gesture,*_,dest=target):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.copy_directory(dest)
            right.connect('pressed',copy_segment)
            b.add_controller(right);self.crumbs.append(b)

    def address(self):
        self.location.set_visible_child_name('edit')
        self.path_entry.set_text(str(self.directory()))
        self.path_entry.grab_focus();self.path_entry.select_region(0,-1)

    def enter_path(self,field):
        raw=field.get_text()
        if not raw:return
        dest=Path(os.path.abspath(self.directory()/os.path.expanduser(raw)))
        pane=self.pane;source=pane.place
        def ready(valid,error):
            if (pane.closed or pane!=self.pane or source!=pane.place or field.get_text()!=raw
                    or self.location.get_visible_child_name()!='edit'):return
            if not valid:self.tell(error or 'Folder unavailable');return
            self.location.set_visible_child_name('trail')
            pane.go(dest);pane.view.grab_focus()
        async_task(lambda:mounted(dest) and dest.is_dir(),ready)
    def read_file(self,path):
        try:return reader_module().Viewer(self,sys.modules[__name__],path.name,path.suffix.lower()=='.pdf',path=path)
        except (OSError,ImportError) as exc:self.tell(str(exc))

    def open_selected(self):
        if self.pane.place=='Trash':self.restore();return
        e=self.pane.first()
        if e:self.open_item(e)
    def open_item(self,e):
        if isinstance(e[0],Deleted):
            if not self.panel.get_visible():self.toggle_preview()
            self.preview();return
        if e[1]:self.pane.go(e[0])
        elif e[0].suffix.lower()=='.zip' and not phone_label(e[0]):self.zip_view([e[0]])
        else:self.external(e[0])
    def directory(self):
        return self.pane.place if isinstance(self.pane.place,Path) else HOME
    def external(self,p):
        def ready(valid,error):
            if not self.get_application():return
            if not valid:self.tell(error or 'Path unavailable');return
            try:Gio.AppInfo.launch_default_for_uri_async(p.as_uri(),None,None,self.external_finished)
            except GLib.Error as ex:self.tell(ex.message)
        async_task(lambda:mounted(p) and p.exists(),ready)
    def external_finished(self,source,result):
        try:Gio.AppInfo.launch_default_for_uri_finish(result)
        except GLib.Error as ex:self.tell(ex.message)
    def nautilus(self):self.open_trash() if self.pane.place=='Trash' else self.external(self.directory())
    def open_trash(self):
        self.pane.go('Trash')
    def launch(self,cmd):
        if self.pane.place=='Trash':return
        e=self.pane.first()
        d=(e[0] if e[1] else e[0].parent) if e else self.directory()
        if not mounted(d) or not d.is_dir():self.tell('Folder unavailable');return
        try:subprocess.Popen([cmd,'--working-directory='+str(d)] if cmd=='gnome-terminal' else [cmd,str(d)],cwd=HOME,start_new_session=True)
        except OSError as ex:self.tell(str(ex))
    def copy_path(self):
        paths=self.pane.paths() or [self.directory()]
        self.get_clipboard().set('\n'.join(map(str,paths)));self.tell('Path copied')
    def preview(self):
        self.preview_id+=1;ver=self.preview_id
        if self.video:
            stream=self.video.get_media_stream()
            if stream:stream.pause()
            self.video=None
        clear(self.viewer)
        e=self.pane.first();count=self.pane.selection.get_selection().get_size()
        for key,b in self.commands.items():
            b.set_sensitive(self.pane.place!='Trash' and {'Paste':bool(self.clip or self.drive_clip) and isinstance(self.pane.place,Path),'New folder':isinstance(self.pane.place,Path),'Rename':count==1}.get(key,count>0))
        for b in [self.undo_btn,self.erase_btn]:b.set_sensitive(count>0 and not self.job)
        self.empty_btn.set_sensitive(bool(self.pane.items) and not self.pane.search.get_text() and not self.job)
        if not self.panel.get_visible():return
        self.open_btn.set_sensitive(count==1);self.copy.set_sensitive(count>0)
        self.open_btn.get_child().get_last_child().set_text('Restore' if self.pane.place=='Trash' else 'Open')
        self.copy.set_tooltip_text('Copy original path' if self.pane.place=='Trash' else 'Copy path')
        self.name.set_text('Select a file');self.meta.set_text('Click to open' if self.settings['click']=='single' else 'Double-click to open');self.path.set_text('')
        if not e or count!=1:
            if count:self.name.set_text(f'{count} selected');self.meta.set_text('Use the file actions below')
            i=Gtk.Image.new_from_file(str(ICON));i.set_pixel_size(86);i.set_vexpand(True);self.viewer.append(i);return
        p,d,n,t=e;typ=mimetypes.guess_type(p.name)[0] or ''
        self.name.set_text(basename(p) if isinstance(p,Path) else p.name);self.name.set_tooltip_text(p.name)
        self.meta.set_text(('Folder' if d else size(n))+'   ·   '+datetime.datetime.fromtimestamp(t).strftime('%d %b %Y'))
        self.path.set_text(str(p.parent));self.path.set_tooltip_text(str(p))
        def fallback():
            i=Gtk.Image(vexpand=True);attach_icon(i,e,78);self.viewer.append(i)
        if d or sensitive(p):fallback();return
        if isinstance(p,Deleted):
            if not p.target or not entry(p.target):fallback();return
            typ=mime(p);p=p.target
        if typ.startswith(('video/','audio/')):
            def play():
                clear(self.viewer);self.video=Gtk.Video.new_for_filename(str(p))
                self.video.set_autoplay(True);self.video.set_vexpand(True);self.viewer.append(self.video)
            if typ.startswith('video/'):
                poster=Gtk.Overlay(vexpand=True)
                poster.set_child(Gtk.Box());self.viewer.append(poster)
                bg=Gtk.Image();bg.picture=Gtk.Picture(can_shrink=True,content_fit=Gtk.ContentFit.CONTAIN)
                poster.add_overlay(bg.picture);poster.add_overlay(bg)
                attach_icon(bg,e,60)
                b=button('Play',play,'media-playback-start','primary')
                b.set_halign(Gtk.Align.CENTER);b.set_valign(Gtk.Align.CENTER);poster.add_overlay(b)
            else:
                b=button('Play preview',play,'media-playback-start','flat');b.set_vexpand(True);b.set_halign(Gtk.Align.CENTER);self.viewer.append(b)
        elif typ=='application/pdf' and self.pane.place!='Trash' and not phone_label(p):
            b=button('Preview PDF',lambda:self.read_file(p),'document-print-preview','flat')
            b.set_vexpand(True);b.set_halign(Gtk.Align.CENTER);self.viewer.append(b)
        elif typ in ['image/png','image/jpeg','image/webp'] and n<24_000_000:
            def loaded(buf,err):
                if self.preview_id!=ver:return
                if err or not buf:fallback();return
                i=Gtk.Picture.new_for_paintable(Gdk.Texture.new_for_pixbuf(buf));i.set_can_shrink(True);i.set_content_fit(Gtk.ContentFit.CONTAIN);i.set_vexpand(True)
                self.viewer.append(i)
            def begin():
                if self.preview_id==ver:async_task(lambda:GdkPixbuf.Pixbuf.new_from_file_at_scale(str(p),520,350,True),loaded)
            GLib.timeout_add(100,begin)
        elif self.pane.place!='Trash' and p.suffix.lower() in ['.txt','.md','.py','.js','.html','.jsx','.css','.ts','.srt']:
            def read():
                with p.open('rb') as f:return f.read(2300).decode('utf8','replace').replace('\x00','')
            def loaded(text,err):
                if self.preview_id!=ver:return
                if err:fallback();return
                sc=Gtk.ScrolledWindow(vexpand=True);sc.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
                tv=Gtk.TextView(editable=False,cursor_visible=False,wrap_mode=Gtk.WrapMode.WORD_CHAR)
                tv.add_css_class('mono');tv.get_buffer().set_text(text);sc.set_child(tv);self.viewer.append(sc)
            b=button('Show excerpt',lambda:async_task(read,loaded),'text-x-generic','flat')
            b.set_vexpand(True);b.set_halign(Gtk.Align.CENTER);self.viewer.append(b)
        else:fallback()
    def ask(self,title,msg,action,fn,value=None,alternative=None,*,default_action=False):
        dialog=Gtk.Window(transient_for=self,modal=True,title=title,default_width=430,resizable=False)
        body=pad(box(True,16),22);dialog.set_child(body)
        txt=Gtk.Label(label=msg,wrap=True,xalign=0,max_width_chars=48);txt.set_wrap_mode(Pango.WrapMode.WORD_CHAR);body.append(txt)
        field=None
        if value is not None:
            field=Gtk.Entry(text=value);body.append(field)
        error=label('','accent');body.append(error)
        def commit():
            try:
                if field is not None:fn(field.get_text())
                else:fn()
            except Exception as e:error.set_text(str(e));return
            dialog.destroy()
        row=box(gap=10);row.set_halign(Gtk.Align.END);body.append(row)
        cancel=button('Cancel',dialog.destroy);row.append(cancel)
        keys=Gtk.EventControllerKey()
        def dismiss(_,key,*args):
            if key!=Gdk.KEY_Escape:return False
            dialog.destroy()
            return True
        keys.connect('key-pressed',dismiss);dialog.add_controller(keys)
        if alternative:
            text,callback=alternative
            row.append(button(text,lambda:(dialog.destroy(),callback())))
        confirm=button(action,commit,css='primary');row.append(confirm)
        if default_action:dialog.set_default_widget(confirm)
        if field is not None:field.connect('activate',lambda *_:commit())
        dialog.present()
        if field is not None:field.grab_focus();field.select_region(0,-1)
        elif default_action:confirm.grab_focus()
        else:cancel.grab_focus()
    def operation(self,fn,msg,done=None,affected=None):
        if self.job:self.tell('Please wait for the current file operation.');return
        self.job=True;self.cliptext.set_text('Working…')
        def finish(_,err):
            self.job=False
            PHONE_PAGES.clear()
            refreshed=done() if not err and done else None
            self.clip_status()
            for page in self.tabs:
                for pane in page:
                    if pane is refreshed:continue
                    if affected is not None and isinstance(pane.place,Path) and pane.place not in affected:continue
                    if pane.place in SCAN_VIEWS:
                        pane.stop_scan();pane.scan_note='Files changed · F5 to rescan';pane.changed(status_only=True)
                    else:pane.load()
            self.tell('Stopped. '+err if err else msg);self.disks()
        async_task(fn,finish,transfer_pool)
    def run_transfer(self,src,target,moving,done=None):
        affected={target}
        if moving:affected.update(p.parent for p in src)
        def run():
            start=last=time.monotonic();total=0
            def progress(delta):
                nonlocal last,total
                total+=delta
                now=time.monotonic()
                if now-last<.25:return
                last=now
                def show(text):
                    if self.job:self.cliptext.set_text(text)
                GLib.idle_add(show,f'{size(total)} · {total/(now-start)/1000000:.1f} MB/s')
            TRANSFERS.set()
            try:transfer(src,target,moving,progress)
            finally:TRANSFERS.clear()
        self.operation(run,'Moved' if moving else 'Copied',done,affected)
    def stage(self,move=False):
        if self.pane.place=='Trash':return
        paths=self.pane.paths()
        if not paths:self.tell('Select files first');return
        self.drive_clip=None;self.clip=paths;self.cut=move;self.clip_status();self.preview()
    def transfer_to(self,moving):
        paths=self.pane.paths()
        if not paths or self.pane.place=='Trash':return
        chooser=Gtk.FileDialog(title='Move to' if moving else 'Copy to',modal=True)
        if isinstance(self.pane.place,Path):
            chooser.set_initial_folder(Gio.File.new_for_path(str(self.pane.place)))
        def chosen(dialog,result):
            try:folder=dialog.select_folder_finish(result)
            except GLib.Error as err:
                if not err.matches(Gtk.DialogError.quark(),Gtk.DialogError.DISMISSED):self.tell(err.message)
                return
            if folder and folder.get_path():self.paste(paths,moving,target=Path(folder.get_path()))
            else:self.tell('Choose a local folder.')
        chooser.select_folder(self,None,chosen)
    def clip_status(self):
        if self.drive_clip:
            self.cliptext.set_text(f'Drive · {len(self.drive_clip[1])} copied');return
        self.cliptext.set_text((('Cut' if self.cut else 'Copied')+f' · {len(self.clip)}') if self.clip else '')
    def paste(self,paths=None,move=None,drop=False,target=None,local=False,*,keyboard=False):
        target=target or self.pane.place
        if not isinstance(target,Path):self.tell('Open the destination folder first');return
        if PHONE_SHARES.get(target):self.tell('Open a shared folder before pasting.');return
        if not paths and self.drive_clip and self.drive_window:
            if not self.drive_window.download(*self.drive_clip,target):
                self.tell('Wait for Drive or choose a local folder.')
            return
        src=paths or self.clip;moving=self.cut if move is None else move
        if not src:self.tell('Copy or cut files in Dinuu first');return
        def reset():
            if moving and self.clip is src:self.clip=[]
        across=any(phone_label(p)!=phone_label(target) for p in src)
        if moving and across:self.tell('Use Copy between devices. Originals stay on the source.');return
        if drop and local and not across and all(p.parent!=target for p in src):
            self.ask('Drop items',f'{len(src)} item(s) → {target}\nChoose Copy when transferring between drives.',
                     'Copy',lambda:self.run_transfer(src,target,False),
                     alternative=('Move',lambda:self.run_transfer(src,target,True)))
            return
        def start():self.run_transfer(src,target,moving,reset)
        if keyboard:
            start();return
        if moving or drop or len(src)>1 or any(phone_label(p) or p.is_dir() for p in src):
            verb='Move' if moving else 'Copy'
            self.ask(verb+' items',f'{verb} {len(src)} item(s) to {target}? Existing files will not be overwritten.',verb,start)
        else:start()
    def mkdir(self):
        d=self.pane.place
        if PHONE_SHARES.get(d):self.tell('Open shared storage first.');return
        if not isinstance(d,Path):self.tell('Open a folder first');return
        def make(name):
            target=dest(d,name);self.operation(lambda:target.mkdir(),'Folder created',affected={d})
        self.ask('New folder',str(d),'Create',make,'New folder')
    def rename(self):
        if self.pane.place=="Trash":self.tell("Restore before renaming.");return
        paths=self.pane.paths()
        if len(paths)!=1:self.tell('Select one item to rename');return
        p=paths[0]
        def rename(name):
            target=dest(p.parent,name);self.operation(lambda:move_item(p,target),'Renamed',affected={p.parent})
        self.ask('Rename','New name for '+p.name,'Rename',rename,p.name)
    def phone_remove(self,name):
        pane=self.pane
        if self.job or pane.loading or self.checking_delete:return
        parent=pane.place;root=PHONE_ROOTS[name];paths=pane.paths()
        if not paths:return
        self.checking_delete=True
        rev=pane.rev
        self.tell('Checking selected phone items…')
        def checked(plan,error):
            self.checking_delete=False
            if pane.closed or pane is not self.pane or pane.rev!=rev or paths!=pane.paths():return
            if error:self.tell(error);return
            files=sum(not row[1] for row in plan)
            folders=len(plan)-files
            listing='\n'.join('• '+repr(path.name) for path in paths[:5])
            if len(paths)>5:listing+=f'\n… and {len(paths)-5} more'
            msg=(f'{name}   /   {parent.relative_to(root)}\n\n{listing}\n\n'
                 f'{files} file(s) and {folders} folder(s), including hidden contents.\n'
                 'This permanently deletes them from the phone. They will not go to Ubuntu Trash.')
            def commit():
                if pane.closed or pane is not self.pane or pane.rev!=rev or pane.paths()!=paths:
                    raise ValueError('Selection changed. Cancel and select again.')
                self.operation(lambda:delete_from_phone(name,root,parent,paths,plan),f'Deleted from {name}',affected={parent})
            self.tell('Review the selection before deleting.')
            self.ask('Delete from '+name,msg,'Delete permanently',commit)
        async_task(lambda:phone_delete_plan(name,root,parent,paths),checked)
    def remove(self):
        name=phone_label(self.pane.place)
        if name:self.phone_remove(name);return
        if self.pane.place=="Trash":self.trash_confirm(self.pane.paths());return
        paths=self.pane.paths()
        if paths:
            desc='\n'.join(str(p) for p in paths[:4])+('…' if len(paths)>4 else '')
            if not self.settings['confirm_trash']:
                self.operation(lambda:trash(paths),'Moved to Trash');return
            self.ask('Move to Trash',f'Move {len(paths)} item(s) to the system Trash?\n\n'+desc,'Move to Trash',lambda:self.operation(lambda:trash(paths),'Moved to Trash'),default_action=True)
    def properties(self):
        paths=self.pane.paths()
        if paths:
            uris=[p.uri if isinstance(p,Deleted) else p.as_uri() for p in paths]
        elif self.pane.place=='Trash':uris=['trash:///']
        elif isinstance(self.pane.place,Path):uris=[self.pane.place.as_uri()]
        else:self.tell('Select a file or folder first.');return
        def finished(bus,result):
            try:bus.call_finish(result)
            except GLib.Error as err:self.tell('Properties: '+err.message)
        bus=self.get_application().get_dbus_connection()
        bus.call('org.freedesktop.FileManager1','/org/freedesktop/FileManager1',
                 'org.freedesktop.FileManager1','ShowItemProperties',
                 GLib.Variant('(ass)',(uris,'')),None,Gio.DBusCallFlags.NONE,15000,None,finished)

    def choose_app(self,paths):
        files=[Gio.File.new_for_path(str(p)) for p in paths]
        dialog=Gtk.AppChooserDialog.new(self,Gtk.DialogFlags.MODAL,files[0])
        def response(d,code):
            app=d.get_app_info() if code==Gtk.ResponseType.OK else None
            d.destroy()
            if app:
                try:app.launch(files,self.get_display().get_app_launch_context())
                except GLib.Error as err:self.tell(err.message)
        dialog.connect('response',response);dialog.present()

    def zip_view(self,paths,option=None):
        paths=tuple(paths)
        if self.job:self.tell('Wait for the current operation.');return
        def ready(data,error):
            if not self.get_application():return
            if error:self.tell('ZIP · '+error);return
            count,total,encrypted,names=data
            if option=='--extract-here' and not encrypted:
                self.unpack(paths);return
            win=Gtk.Window(title='Dinuu · ZIP',transient_for=self,modal=True,
                           destroy_with_parent=True,default_width=510,default_height=410)
            body=pad(box(True,10),18);win.set_child(body)
            body.append(label(paths[0].name if len(paths)==1 else f'{len(paths)} ZIP archives','title2'))
            body.append(label(f'{count} entries · {size(total)} unpacked','muted'))
            listing=box(True,5)
            for name in names:
                row=box(gap=6);row.append(icon('folder' if name.endswith('/') else 'text-x-generic',16))
                row.append(label(name,expand=True));listing.append(row)
            if count>len(names):listing.append(label(f'… and {count-len(names)} more','muted'))
            sc=Gtk.ScrolledWindow(vexpand=True,hscrollbar_policy=Gtk.PolicyType.NEVER)
            sc.set_child(listing);body.append(sc)
            body.append(label('Extract into a new folder inside','muted'))
            field=Gtk.Entry(text=str(paths[0].parent));body.append(field)
            secret=Gtk.PasswordEntry(show_peek_icon=True) if encrypted else None
            if secret:
                body.append(label('ZIP password','muted'));body.append(secret)
            def start(here):
                if self.job:return
                raw=field.get_text()
                if not here and not raw:field.grab_focus();return
                parent=None if here else Path(os.path.abspath(paths[0].parent/os.path.expanduser(raw)))
                password=secret.get_text().encode() if secret else None
                if secret and not password:secret.grab_focus();return
                win.destroy();self.unpack(paths,parent,password)
            actions=box(gap=8);body.append(actions)
            actions.append(button('Cancel',win.destroy,css='flat'))
            actions.append(label('',expand=True))
            actions.append(button('Extract Here',lambda:start(True),'archive-extract'))
            actions.append(button('Extract To',lambda:start(False),'folder-open','primary'))
            field.connect('activate',lambda *_:start(False))
            keys=Gtk.EventControllerKey()
            keys.connect('key-pressed',lambda _,k,*args:(win.destroy() or True) if k==Gdk.KEY_Escape else False)
            win.add_controller(keys);win.present()
            if option=='--extract':field.grab_focus();field.select_region(0,-1)
        self.tell('Reading ZIP…')
        async_task(lambda:inspect_zip(paths),ready)

    def unpack(self,paths,parent=None,password=None):
        pane=self.pane;origin=pane.place;created=[]
        last=0
        def progress(done,total):
            nonlocal last
            now=time.monotonic()
            if now-last<.25:return
            last=now
            GLib.idle_add(self.cliptext.set_text,f'Extracting · {size(done)} / {size(total)}')
        def run():
            for path in paths:
                created.append(extract_zip(path,parent or path.parent,progress,password))
        def finish():
            if pane.closed or pane.place!=origin or self.pane!=pane:return
            pane.go(created[0].parent,reveal=created[0])
            return pane
        self.operation(run,'ZIP extracted',finish,{parent or p.parent for p in paths})

    def archive_action(self,paths,option):
        if option in ('--extract','--extract-here') and all(p.suffix.lower()=='.zip' for p in paths):
            self.zip_view(paths,option);return
        pane=self.pane
        argv=['/usr/bin/file-roller',option,'--default-dir='+str(paths[0].parent),*map(str,paths)]
        def check():
            for path in paths:validate(path)
        def finish(proc,result):
            try:proc.wait_check_finish(result)
            except GLib.Error as err:self.tell('Archive Manager: '+err.message)
            if not pane.closed and pane.place in {p.parent for p in paths}:pane.load()
        def launch(_,err):
            if err:self.tell(err);return
            try:
                proc=Gio.Subprocess.new(argv,Gio.SubprocessFlags.NONE)
                proc.wait_check_async(None,finish)
            except GLib.Error as ex:self.tell(ex.message)
        async_task(check,launch)

    def run_script(self,script,paths,directory):
        def run():
            if not script.is_file() or script.is_symlink() or not os.access(script,os.X_OK):
                raise ValueError('Choose an executable script.')
            if any('\n' in str(p) for p in paths):raise ValueError('Script selections cannot contain line breaks.')
            env=dict(os.environ,NAUTILUS_SCRIPT_CURRENT_URI=directory.as_uri(),
                     NAUTILUS_SCRIPT_SELECTED_FILE_PATHS=''.join(str(p)+'\n' for p in paths),
                     NAUTILUS_SCRIPT_SELECTED_URIS=''.join(p.as_uri()+'\n' for p in paths))
            args=[p.name if p.parent==directory and not p.name.startswith('-') else str(p) for p in paths]
            subprocess.Popen([str(script),*args],cwd=directory,env=env,start_new_session=True)
        self.ask('Run script?',f'{script.name}\n{len(paths)} selected · {directory}\nOnly run scripts you trust.','Run',run)

    def new_document(self,directory,template=None):
        def create(name):
            target=dest(directory,name)
            def write():
                if template:copy_item(template,target)
                else:target.touch(exist_ok=False)
            self.operation(write,'Document created',affected={directory})
        self.ask('New Document',str(directory),'Create',create,template.name if template else 'New Document.txt')

    def numbered_rename(self,rows):
        def rename(base):
            pairs=[]
            for i,(path,is_dir,*_) in enumerate(rows,1):
                name=f'{base} {i:02d}'+('' if is_dir else path.suffix)
                pairs.append((path,dest(path.parent,name)))
            def apply():
                for path,target in pairs:
                    validate(path)
                    if os.path.lexists(target):raise ValueError('Already exists: '+target.name)
                for path,target in pairs:move_item(path,target)
            if not base.strip():raise ValueError('Enter a name.')
            self.ask('Rename selection?',f'{len(pairs)} items in display order\n'+
                     '\n'.join(f'{p.name} → {t.name}' for p,t in pairs[:5]),'Rename',
                     lambda:self.operation(apply,'Renamed',affected={p.parent for p,t in pairs}))
        self.ask('Rename items','Enter a base name. Numbers start at 01. File extensions are kept.','Preview',rename,'Item')

    def menu(self,widget,x,y):
        pane=self.pane;place=pane.place
        selection=pane.selection.get_selection()
        rows=[pane.display[selection.get_nth(i)] for i in range(selection.get_size())]
        paths=[r[0] for r in rows]
        one=len(rows)==1
        pop=Gtk.Popover();pop.set_parent(widget)
        sc=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,propagate_natural_height=True,
                              max_content_height=max(235,min(650,self.get_height()-100)))
        content=pad(box(True,3),5);content.set_size_request(254,-1)
        content.add_css_class('file-menu')
        sc.set_kinetic_scrolling(False)
        sc.set_child(content);pop.set_child(sc)
        rect=Gdk.Rectangle();rect.x=int(x);rect.y=int(y);rect.width=rect.height=1;pop.set_pointing_to(rect)
        pages=[]
        def add(title,fn,sym,sub=False,back=False):
            def invoke():
                if pane is not self.pane or pane.place!=place or pane.paths()!=paths:
                    pop.popdown();self.tell('Selection changed. Open the menu again.');return
                try:fn()
                except (OSError,ValueError,GLib.Error) as err:self.tell(str(err))
            def call():
                if sub or back:invoke()
                else:
                    pop.set_child(None)
                    pop.popdown()
                    GLib.idle_add(invoke)
            b=button(title,call,sym,'flat')
            text=b.get_child().get_last_child();text.set_max_width_chars(34);text.set_hexpand(True)
            b.is_group=sub
            if sub:b.get_child().append(icon('go-next',15))
            if back:b.add_css_class('title2')
            content.append(b)
            return b
        def sep():content.append(Gtk.Separator())
        def show(index=None):
            clear(content)
            title,build,_=pages[-1]
            if len(pages)>1:
                b=add(title,back,'go-previous',back=True)
                sep()
            build()
            sc.get_vadjustment().set_value(0)
            if index is not None:
                controls=[b for b in content if isinstance(b,Gtk.Button)]
                if controls:controls[min(index,len(controls)-1)].grab_focus()
        def back():
            if len(pages)>1:show(pages.pop()[2])
        def group(title,sym,build):
            index=sum(isinstance(b,Gtk.Button) for b in content)
            def enter():
                pages.append((title,build,index))
                show(1)
            add(title,enter,sym,sub=True)
        def navigate(_,key,code,mods):
            if key in (Gdk.KEY_Left,Gdk.KEY_BackSpace) and len(pages)>1:
                back();return True
            focus=self.get_focus()
            if key==Gdk.KEY_Right and getattr(focus,'is_group',False):
                focus.emit('clicked');return True
            return False
        keys=Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed',navigate);pop.add_controller(keys)
        def files_page(folder,is_script):
            if is_script:
                def open_scripts():
                    folder.mkdir(mode=0o700,parents=True,exist_ok=True);pane.go(folder)
                add('Open Scripts Folder',open_scripts,'folder-open')
            else:add('Text Document',lambda:self.new_document(place),'text-x-generic')
            if not folder or not folder.is_dir():return
            for item in sorted(folder.iterdir(),key=lambda p:p.name.casefold()):
                if item.name.startswith('.') or item.is_symlink():continue
                if item.is_dir():
                    group(item.name,'folder',lambda p=item:files_page(p,is_script))
                elif item.is_file():
                    if not is_script:add(item.name,lambda p=item:self.new_document(place,p),'text-x-generic')
                    elif os.access(item,os.X_OK):
                        add(item.name,lambda p=item:self.run_script(p,paths,directory),'application-x-executable')
        directory=place if isinstance(place,Path) else (paths[0].parent if paths else HOME)
        local=not phone_label(directory) and not any(phone_label(p) for p in paths)
        def scripts():
            group('Scripts','utilities-terminal',lambda:files_page(Path(GLib.get_user_data_dir())/'nautilus/scripts',True))
        def open_options():
            if not rows or one or dirs:
                locations=([place] if not rows else paths if dirs else [first.parent])
                prefix='Open' if not rows or dirs else 'Open Parent Folder'
                def open_locations(windows):
                    if not windows and len(self.tabs)+len(locations)>6:
                        self.tell('Dinuu supports up to six tabs per window.');return
                    def open_all():
                        for path in locations:
                            if windows:self.new_window(path)
                            else:self.new_tab(path)
                    if windows and len(locations)>5:
                        self.ask('Open windows?',f'Open {len(locations)} separate Dinuu windows?','Open',open_all)
                    else:open_all()
                add(prefix+' in New Tab',lambda:open_locations(False),'tab-new')
                add(prefix+' in New Window',lambda:open_locations(True),'window-new')
            if local:
                add('Open With…',lambda:self.choose_app(paths or [place]),'system-run')
                if one or not rows:add('Open in Terminal',lambda:self.launch('gnome-terminal'),'utilities-terminal')
            if rows and (place in SCAN_VIEWS or (one and first.parent!=place)):
                add('Show in Folder',lambda:pane.go(first.parent,reveal=first),'folder-open')
            if local and one and files and os.access(first,os.X_OK):
                add('Run as a Program…',lambda:self.ask('Run program?',str(first)+'\nOnly run programs you trust.',
                    'Run',lambda:subprocess.Popen([str(first)],cwd=first.parent,start_new_session=True)),'system-run')
        def destinations():
            add('Copy Path',self.copy_path,'edit-copy')
            add('Copy To…',lambda:self.transfer_to(False),'edit-copy')
            add('Move To…',lambda:self.transfer_to(True),'folder')
            if local:
                sep()
                add('Upload to Google Drive…',lambda:self.open_drive(paths),'folder-remote')
                if files:
                    args=[a for p in paths for a in ('--attach',str(p))]
                    add('Email…',lambda:subprocess.Popen(['/usr/bin/xdg-email',*args],cwd=HOME),'mail-send')
        def archive():
            if files and all(p.name.lower().endswith(ARCHIVE_SUFFIXES) for p in paths):
                add('Extract Here',lambda:self.archive_action(paths,'--extract-here'),'archive-extract')
                add('Extract To…',lambda:self.archive_action(paths,'--extract'),'folder-open')
                sep()
            add('Compress…',lambda:self.archive_action(paths,'--add'),'package-x-generic')
        def folder_options():
            if isinstance(place,Path):
                if rows:add('New Folder…',self.mkdir,'folder-new')
                if rows and (self.clip or self.drive_clip):add('Paste Here',self.paste,'edit-paste')
                add('Show Hidden Files',self.hidden,'view-reveal')
            add('List View' if pane.grid else 'Grid View',pane.swap_view,'view-list')
            add('Settings',self.preferences,'preferences-system')
        first=paths[0] if rows else None
        dirs=bool(rows) and all(row[1] for row in rows)
        files=bool(rows) and all(not row[1] for row in rows)
        def main():
            if place=='Trash':
                if rows:
                    add('Restore',self.restore,'edit-undo')
                    add('Copy original path',self.copy_path,'edit-copy')
                    sep();add('Delete permanently…',self.remove,'edit-delete')
                else:
                    add('Select All',pane.selection.select_all,'edit-select-all')
                    sep();add('Empty Trash…',self.empty_trash,'user-trash')
                sep()
                add('Properties',self.properties,'document-properties')
                add('Settings',self.preferences,'preferences-system')
                return
            if rows:
                if one:add('Open',self.open_selected,'document-open')
                if one and files and local and readable(first):
                    add('Preview   Space',lambda:self.read_file(first),'document-print-preview')
                if local or one or dirs or place in SCAN_VIEWS:
                    group('Open Options','window-new',open_options);sep()
                add('Cut',lambda:self.stage(True),'edit-cut')
                add('Copy',self.stage,'edit-copy')
                if one and dirs and (self.clip or self.drive_clip):add('Paste Into Folder',lambda:self.paste(target=first),'edit-paste')
                group('Copy, Move & Share','folder-remote',destinations)
                if one:add('Rename…',self.rename,'document-edit')
                elif local:add('Rename…',lambda:self.numbered_rename(rows),'document-edit')
                if local:
                    sep()
                    if dirs:
                        pinned=all(p in self.pins for p in paths)
                        add('Unpin' if pinned else 'Pin to Sidebar',lambda:self.change_pins(paths,remove=pinned),'starred')
                    if one and files and first.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.bmp'):
                        add('Set as Background…',lambda:self.wallpaper(first),'preferences-desktop-wallpaper')
                    if files and all(p.name.lower().endswith(ARCHIVE_SUFFIXES) for p in paths):
                        group('Archive','package-x-generic',archive)
                    else:add('Compress…',lambda:self.archive_action(paths,'--add'),'package-x-generic')
                    scripts()
                group('Folder Options','preferences-system',folder_options)
                sep()
                if local:add('Move to Trash',self.remove,'user-trash')
                elif not PHONE_SHARES.get(place):add('Delete from phone…',self.remove,'edit-delete')
                add('Properties',self.properties,'document-properties')
            else:
                if isinstance(place,Path):
                    add('New Folder…',self.mkdir,'folder-new')
                    if local:
                        def templates():
                            root=GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_TEMPLATES)
                            files_page(Path(root) if root and Path(root)!=HOME else None,False)
                        group('New Document','document-new',templates)
                    if self.clip or self.drive_clip:add('Paste Here',self.paste,'edit-paste')
                    sep()
                    group('Open Options','window-new',open_options)
                    if local:scripts()
                    sep()
                add('Select All',pane.selection.select_all,'edit-select-all')
                group('View & Settings','preferences-system',folder_options)
                if isinstance(place,Path):add('Properties',self.properties,'document-properties')
        pages.append(('',main,0));show()
        def release(p):
            p.remove_controller(keys)
            pages.clear();clear(content)
            p.set_child(None)
            if p.get_parent():p.unparent()
            return False
        # Allow pending GTK pointer events to drain before detaching the popup.
        def closed(p):
            p.disconnect(close_id)
            GLib.timeout_add(165,release,p)
        close_id=pop.connect('closed',closed);pop.popup()
        return pop

    def wallpaper(self,path):
        def apply():
            settings=Gio.Settings.new('org.gnome.desktop.background')
            settings.delay()
            for key in ('picture-uri','picture-uri-dark'):
                if not settings.set_string(key,path.as_uri()):raise ValueError('Background settings are locked.')
            settings.apply()
        self.ask('Set as Background?',f'Use {path.name} for both light and dark desktops?','Set Background',apply)

    def main_menu(self,widget):
        pop=Gtk.Popover();pop.set_parent(widget)
        body=pad(box(True,2),5);pop.set_child(body)
        def add(title,sym,fn):
            def run():pop.popdown();fn()
            body.append(button(title,run,sym,'flat'))
        add('New tab   Ctrl+T','tab-new',self.new_tab)
        add('New window   Ctrl+N','window-new',self.new_window)
        add('New folder   Ctrl+Shift+N','folder-new',self.mkdir)
        body.append(Gtk.Separator())
        add('Show hidden files   Ctrl+H','view-reveal',self.hidden)
        add('Split view   F3','view-dual',self.split)
        add('Preview   F4','document-print-preview',self.toggle_preview)
        add('Select all   Ctrl+A','edit-select-all',self.pane.selection.select_all)
        if self.pane.place=='Trash':
            add('Restore selection','edit-undo',self.restore)
            add('Empty Trash…','user-trash',self.empty_trash)
        body.append(Gtk.Separator())
        add('Preferences','preferences-system',self.preferences)
        add('Keyboard shortcuts','preferences-desktop-keyboard',self.shortcuts)
        add('About Dinuu','help-about',self.about)
        pop.connect('closed',lambda p:GLib.idle_add(p.unparent));pop.popup()
    def new_window(self,place=None):
        w=Dinuu(self.get_application(),place or self.pane.place);w.present()
        return w
    def about(self):
        dialog=Gtk.AboutDialog(transient_for=self,modal=True,program_name='Dinuu',version='1.18.0',logo_icon_name=APPID,
                               comments='Your independent GTK file manager for Ubuntu.')
        dialog.present()
    def shortcuts(self):
        dialog=Gtk.Window(transient_for=self,modal=True,title='Keyboard shortcuts',default_width=420)
        body=pad(box(True,12),20);dialog.set_child(body)
        for title,keys in [('Notebook','Ctrl + Shift + J'),('New window','Ctrl + N'),('New / close tab','Ctrl + T / W'),('Preview','F4'),('Icon size','Ctrl + scroll / 0'),('Split view','F3'),('Go to folder','Ctrl + L'),('Filter / hidden files','Ctrl + F / H'),('Copy / cut / paste','Ctrl + C / X / V'),('Back / forward','Backspace / Shift + Backspace'),('Parent folder','Alt + ↑'),('Toggle selection','Ctrl + click'),('Select range','Shift + click'),('Properties / menu','Alt + Enter / Shift + F10'),('Rename / trash','F2 / Delete'),('Restore from Trash','Ctrl + R'),('New folder','Ctrl + Shift + N'),('Refresh','F5'),('Preferences','Ctrl + ,')]:
            row=box(gap=22);row.append(label(title,'',True));row.append(label(keys,'accent'));body.append(row)
        body.append(button('Done',dialog.destroy,css='primary'));dialog.present()
    def preferences(self):
        dialog=Gtk.Window(transient_for=self,modal=True,title='Dinuu Preferences',default_width=490,default_height=670)
        sc=Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER);dialog.set_child(sc)
        body=pad(box(True,12),20);sc.set_child(body)
        def heading(text):
            body.append(Gtk.Separator());body.append(label(text,'title2'))
        def setval(key,v):
            if key=='sort':self.remember_sort(key,v);return
            self.settings[key]=v;self.save()
            if key=='accent':self.style()
            for page in self.tabs:
                for pane in page:
                    if key=='hidden':pane.hidden=v
                    if key=='view':pane.user_mode=None
                    if key in ['hidden','view','thumbs','limit','folders','reverse']:pane.load(True)
            self.sync()
        def choice(key,title,pairs):
            row=box(gap=12);row.append(label(title,'',True));body.append(row)
            values=[v for v,t in pairs];dd=Gtk.DropDown.new_from_strings([t for v,t in pairs])
            dd.set_selected(values.index(self.settings[key]) if self.settings[key] in values else 0)
            dd.connect('notify::selected',lambda b,_:setval(key,values[b.get_selected()]));row.append(dd)
        def check(key,name):
            row=box(gap=12);row.append(label(name,'',True));body.append(row)
            b=Gtk.Switch(active=self.settings.get(key,True));row.append(b)
            b.connect('notify::active',lambda btn,_:setval(key,btn.get_active()))
        body.append(label('Opening files and folders','title2'))
        choice('click','Open items with',[('single','Single click'),('double','Double click')])
        check('extra_buttons','Back and forward mouse buttons')
        check('confirm_trash','Confirm before moving to Trash')
        heading('Views and sorting')
        choice('view','Default view',[('grid','Grid'),('list','List'),('adaptive','Adaptive')])
        choice('sort','Sort by',[(1,'Name A–Z'),(4,'Name Z–A'),(0,'Modified'),(2,'Size'),(3,'Type')])
        check('folders','Show folders first');check('reverse','Reverse modified, size and type order');check('hidden','Show hidden files')
        heading('Preview and performance')
        choice('thumbs','Show thumbnails',[('always','All files'),('local-only','Local only'),('never','Never')])
        choice('limit','Thumbnail limit',[(n,str(n)+' MB') for n in sorted({10,50,100,512,1024,self.settings['limit']})])
        check('preview','Show preview pane');check('storage','Show drive storage')
        choice('accent','Accent colour',[(a,a) for a in ['Iris','Ocean','Ember']])
        def reset():
            self.settings.update(files_defaults());self.remember_sort('sort',self.settings['sort']);dialog.destroy()
            for page in self.tabs:
                for pane in page:
                    pane.user_mode=None;pane.hidden=self.settings['hidden'];pane.build_view();pane.load(True)
            self.sync();self.tell('Imported Ubuntu Files preferences into Dinuu')
        body.append(button('Use current Ubuntu Files defaults',reset,'view-refresh'))
        body.append(label('Ubuntu Files settings stay unchanged.','muted'))
        body.append(button('Done',dialog.destroy,css='primary'));dialog.present()
    def trash_confirm(self,paths,restore=False,empty=False):
        if self.job or self.pane.loading:return
        if not paths:self.tell('Trash is empty' if empty else 'Select items in Trash first');return
        if not all(isinstance(p,Deleted) for p in paths):return
        names='\n'.join(str(p) for p in paths[:4])+('\n…' if len(paths)>4 else '')
        title='Restore' if restore else 'Empty Trash' if empty else 'Delete permanently'
        prompt='Restore to original location?' if restore else 'This cannot be undone. Permanently delete these items?'
        self.ask(title,f'{prompt}\n\n{len(paths)} item(s)\n{names}',title,
            lambda:self.operation(lambda:trash_operation(paths,restore),'Restored' if restore else 'Deleted permanently'),
            default_action=not restore and not empty)
    def restore(self):
        if self.pane.place=='Trash':self.trash_confirm(self.pane.paths(),True)
    def empty_trash(self):
        if self.pane.search.get_text():self.tell('Clear search before emptying Trash');return
        if self.pane.place=='Trash' and not self.pane.loading:self.trash_confirm([e[0] for e in self.pane.items],empty=True)
    def quick_type(self,ctrl,key,code,mods):
        p=self.pane
        focus=self.get_focus()
        if mods&Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key)==Gdk.KEY_f:
            p.open_search();return True
        if key==Gdk.KEY_Escape and p.search.get_visible() and self.location.get_visible_child_name()!='edit':
            p.close_search();return True
        if mods&Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key)==Gdk.KEY_l:
            self.address();return True
        if self.location.get_visible_child_name()=='edit':
            if key==Gdk.KEY_Escape:
                self.location.set_visible_child_name('trail');p.view.grab_focus();return True
            return False
        if not (focus and focus.get_ancestor(Gtk.Popover)):
            alt=bool(mods&Gdk.ModifierType.ALT_MASK)
            plain=not mods&(Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.SUPER_MASK)
            if plain and alt and key in (Gdk.KEY_Return,Gdk.KEY_KP_Enter):self.properties();return True
            if plain and (key==Gdk.KEY_Back or alt and key in (Gdk.KEY_Left,Gdk.KEY_KP_Left)):
                p.move(-1);return True
            if plain and (key==Gdk.KEY_Forward or alt and key in (Gdk.KEY_Right,Gdk.KEY_KP_Right)):
                p.move(1);return True
            if plain and alt and key in (Gdk.KEY_Up,Gdk.KEY_KP_Up):self.parent();return True
            if plain and not alt and key==Gdk.KEY_BackSpace and not isinstance(focus,(Gtk.Text,Gtk.Entry,Gtk.TextView)):
                if mods&Gdk.ModifierType.SHIFT_MASK:p.move(1)
                elif p.index:p.move(-1)
                else:self.parent()
                return True
        if key in (Gdk.KEY_Delete,Gdk.KEY_KP_Delete) and (self.pane.place=='Trash' or phone_label(self.pane.place)) and not isinstance(self.get_focus(),(Gtk.Text,Gtk.Entry,Gtk.TextView)):
            self.remove();return True
        if key==Gdk.KEY_F4:self.toggle_preview();return True
        if mods&Gdk.ModifierType.CONTROL_MASK:
            if key in [Gdk.KEY_plus,Gdk.KEY_equal,Gdk.KEY_KP_Add]:p.zoom(1);return True
            if key in [Gdk.KEY_minus,Gdk.KEY_KP_Subtract]:p.zoom(-1);return True
            if key in [Gdk.KEY_0,Gdk.KEY_KP_0]:p.zoom(0);return True
        if mods&(Gdk.ModifierType.CONTROL_MASK|Gdk.ModifierType.ALT_MASK|Gdk.ModifierType.SUPER_MASK):return False
        focus=self.get_focus()
        if isinstance(focus,(Gtk.Text,Gtk.Entry,Gtk.TextView)) or (focus and focus.get_ancestor(Gtk.Popover)):return False
        if key==Gdk.KEY_space:
            e=p.first()
            if e and not e[1] and readable(e[0]) and not phone_label(e[0]) and p.selection.get_selection().get_size()==1:
                self.read_file(e[0]);return True
        u=Gdk.keyval_to_unicode(key)
        if u and chr(u).isprintable() and not chr(u).isspace():
            p.open_search();p.search.set_position(-1)
            if ctrl.forward(p.search.get_delegate()):return True
            p.search.set_text(p.search.get_text()+chr(u));p.search.set_position(-1)
            return True
        return False
    def key(self,ctrl,key,code,mods):
        p=self.pane;k=Gdk.keyval_to_lower(key)
        if k==Gdk.KEY_Escape:
            if p.search.get_visible():p.close_search();return True
            p.view.grab_focus();p.clear_selection()
        elif mods&Gdk.ModifierType.CONTROL_MASK and k==Gdk.KEY_f:p.open_search()
        elif isinstance(self.get_focus(),(Gtk.Text,Gtk.Entry,Gtk.TextView)):return False
        elif mods&Gdk.ModifierType.CONTROL_MASK:
            actions={Gdk.KEY_comma:self.preferences,Gdk.KEY_n:self.new_window,Gdk.KEY_t:self.new_tab,Gdk.KEY_w:lambda:self.close_tab(self.tab),Gdk.KEY_l:self.address,
                     Gdk.KEY_h:self.hidden,Gdk.KEY_c:self.stage,Gdk.KEY_x:lambda:self.stage(True),Gdk.KEY_v:lambda:self.paste(keyboard=True),
                     Gdk.KEY_a:p.selection.select_all,Gdk.KEY_r:self.restore if p.place=="Trash" else self.refresh}
            if k==Gdk.KEY_j and mods&Gdk.ModifierType.SHIFT_MASK:self.open_notebook()
            elif k==Gdk.KEY_n and mods&Gdk.ModifierType.SHIFT_MASK:self.mkdir()
            elif k==Gdk.KEY_a and mods&Gdk.ModifierType.SHIFT_MASK:p.clear_selection()
            elif k==Gdk.KEY_i:
                mask=Gtk.Bitset.new_range(0,len(p.display))
                inverted=mask.copy();inverted.subtract(p.selection.get_selection())
                p.selection.set_selection(inverted,mask)
            elif k in actions:actions[k]()
            else:return False
        elif k==Gdk.KEY_Menu or (k==Gdk.KEY_F10 and mods&Gdk.ModifierType.SHIFT_MASK):
            self.menu(p.sc,p.sc.get_width()/2,p.sc.get_height()/2)
        elif k==Gdk.KEY_F5:self.refresh()
        elif k==Gdk.KEY_F3:self.split()
        elif k==Gdk.KEY_F2:self.rename()
        elif k==Gdk.KEY_Delete:self.remove()
        elif k==Gdk.KEY_Left and mods&Gdk.ModifierType.ALT_MASK:p.move(-1)
        elif k==Gdk.KEY_Right and mods&Gdk.ModifierType.ALT_MASK:p.move(1)
        elif k==Gdk.KEY_Up and mods&Gdk.ModifierType.ALT_MASK:self.parent()
        else:return False
        return True
    def reusable_workspace(self):
        p=self.pane
        return (not TEST and not self.expiring and len(sys.argv)==1
                and len(self.get_application().get_windows())==1 and len(self.tabs)==1
                and self.tab.get_first_child()==self.tab.get_last_child()
                and p.history==['Workspace'] and not p.search.get_text() and not p.error
                and not p.paths() and not self.clip and not self.video and not self.checking_delete
                and not p.sweep and not self.local_drag and not self.side_drag)
    def expire_workspace(self):
        self.park_timer=0
        if not self.get_visible():
            self.expiring=True
            self.get_application().set_inactivity_timeout(0)
            self.close()
        return False
    def reopen(self):
        if self.park_timer:
            GLib.source_remove(self.park_timer);self.park_timer=0
        self.present()
        p=self.pane
        if p.loading or self.recheck:return
        # Keep the already drawn recent items until fresh data arrives.
        version=p.rev
        self.recheck=True
        def ready(items,error):
            self.recheck=False
            if p.closed or version!=p.rev or p.place!='Workspace':return
            if error or items==p.items:return
            if p.paths() or p.sweep or self.local_drag or p.search.get_text():
                p.status.set_text('Recent files changed · F5 to refresh');return
            p.items=items;p.render()
        async_task(lambda:read_page('Workspace'),ready)
    def closing(self,*_):
        if self.job:self.tell('Wait for the file operation to finish.');return True
        if self.drive_window:
            if self.drive_window.busy:
                self.tell('Wait for the Google Drive request to finish.');return True
            self.drive_window.close()
        if self.reusable_workspace():
            if self.zoom_save:self.save()
            if self.notice:GLib.source_remove(self.notice);self.notice=0
            self.message.set_visible(False)
            self.set_visible(False)
            if not self.park_timer:self.park_timer=GLib.timeout_add(30000,self.expire_workspace)
            return True
        GLib.source_remove(self.timer)
        self.end_side_drag()
        GLib.source_remove(self.phone_timer)
        if self.zoom_save:self.save()
        for page in self.tabs:
            for p in page:p.close()
        self.preview_id+=1
        if self.video:
            stream=self.video.get_media_stream()
            if stream:stream.pause()
        if hasattr(self,'layout_handler') and self.get_surface():self.get_surface().disconnect(self.layout_handler)
        Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(),self.palette)
        return False

def start(app):
    for window in app.get_windows():
        if isinstance(window,Dinuu) and window.park_timer:
            window.reopen();return
    if app.get_active_window():app.get_active_window().present();return
    initial='Workspace'
    args=[a for a in sys.argv[1:] if a!='--drive']
    if len(args)==1 and not TEST and Path(args[0]).is_dir():initial=Path(args[0]).resolve()
    w=Dinuu(app,initial);w.present()
    if '--drive' in sys.argv:w.open_drive()
    if len(sys.argv)==3 and sys.argv[1]=='--phone' and sys.argv[2] in PHONES:
        GLib.idle_add(w.phone_dialog,sys.argv[2])
    if TEST:
        from test_dinuu import exercise
        exercise(w,app)

def main():
    import faulthandler, signal
    if sys.stderr is not None:
        faulthandler.enable()
        # Get thread stacks even if GTK is blocked, without ending a transfer.
        faulthandler.register(signal.SIGUSR1,all_threads=True)
    GLib.set_application_name('Dinuu')
    if TEST:sys.path.insert(0,str(ICON.parent))
    app=Gtk.Application(application_id=APPID,flags=Gio.ApplicationFlags.NON_UNIQUE if TEST or sys.argv[1:2]==["--phone"] else Gio.ApplicationFlags.DEFAULT_FLAGS)
    if len(sys.argv)==1:app.set_inactivity_timeout(30000)
    GLib.timeout_add_seconds(48*3600,clear_memory_caches)
    app.connect('activate',start)
    app.connect('shutdown',lambda *_:print('Dinuu: normal application shutdown',file=sys.stderr,flush=True))
    app.run([sys.argv[0]])

if __name__=='__main__':main()
