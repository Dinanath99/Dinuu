#!/usr/bin/python3 -I
"""Dinuu's on-demand, local notebook. Never starts a background service."""
import datetime as dt
import math
import cairo
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import reminders
import gi
gi.require_version('Gtk','4.0')
from gi.repository import Gtk, Gdk, GLib, Pango

ROOT=Path.home()/'.local/share/dinuu/notebook'
PROJECTS=['Personal','All projects','Development','Research','Dinuu']
TABS=['Daily Notes','Weekly Notes','Goals','Tasks & Alarms','All Notes']
DAY=dt.timedelta(days=1)

def connect():
    ROOT.mkdir(parents=True,exist_ok=True,mode=0o700)
    path=ROOT/'journal.sqlite3'
    if ROOT.resolve()!=ROOT or path.is_symlink():
        raise OSError('Notebook needs a local folder without symbolic links.')
    db=sqlite3.connect(path,timeout=.25)
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, title TEXT NOT NULL,
          daily INTEGER NOT NULL, alarm TEXT, sound INTEGER NOT NULL, last_sent TEXT);
        CREATE INDEX IF NOT EXISTS by_date ON tasks(daily,day);
        CREATE TABLE IF NOT EXISTS completed(
          task INTEGER REFERENCES tasks(id) ON DELETE CASCADE, day TEXT, PRIMARY KEY(task,day));
        CREATE TABLE IF NOT EXISTS notes(
          kind INTEGER, day TEXT, title TEXT, project TEXT, focus TEXT, progress TEXT, next TEXT,
          PRIMARY KEY(kind,day));
        CREATE TABLE IF NOT EXISTS goals(
          id INTEGER PRIMARY KEY, week TEXT, title TEXT, done INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS weekly_goals ON goals(week,id);
    """)
    return db

STYLE=b"""
window {background:#15161e;color:#eeedf6;}
headerbar {background:#20212b;color:#eeedf6;}
button,entry,dropdown button {background:#2a2b3a;color:#efedf8;border:1px solid #414252;
  box-shadow:none;text-shadow:none;border-radius:9px;padding:6px 11px;}
button:hover {background:#37374c;}
button.chosen {background:#453963;border-color:#ad92ff;}
button.danger {color:#ffb3bc;background:#392632;border-color:#593540;padding:5px 9px;}
button.danger:hover {background:#603447;}
button.primary {background:#7053d2;border-color:#9377f3;}
button.flat {background:transparent;border-color:transparent;padding:5px;}
button.flat:hover {background:#343348;}
.card {background:#20212c;border:1px solid #38394a;border-radius:15px;padding:17px;}
.editor {background:linear-gradient(135deg,#292739,#20212b);border-color:#48435c;}
.muted {color:#b1b3ca;font-size:12px;}
.caption {color:#c6b1ff;font-size:11px;letter-spacing:1.5px;font-weight:bold;}
.big {font-size:25px;font-weight:bold;}
.title {font-size:17px;font-weight:bold;}
entry.heading {font-size:20px;font-weight:bold;background:transparent;border:0;
 border-bottom:1px solid #454457;border-radius:0;padding:4px 0;}
textview, textview text {background:#191a24;color:#ebeaf7;}
textview {border:1px solid #353647;border-radius:9px;}
textview:focus,entry:focus {border-color:#b398ff;}
textview text selection,entry selection {background:#6751aa;color:white;}
.good {color:#84dfc2;font-size:12px;}
.error {color:#ff9ca7;}
checkbutton {padding:6px 0;}
checkbutton:checked label {color:#a8abc2;text-decoration-line:line-through;}
check:checked {background:#785bd8;}
"""
def box(v=False,g=8):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if v else Gtk.Orientation.HORIZONTAL,spacing=g)

def lab(text,style='',expand=False):
    a=Gtk.Label(label=text,xalign=0,hexpand=expand,ellipsize=Pango.EllipsizeMode.END)
    if style:a.add_css_class(style)
    return a

def btn(text,fn,style=''):
    b=Gtk.Button(label=text)
    if style:b.add_css_class(style)
    b.connect('clicked',lambda *_:fn())
    return b

def clear(parent):
    while parent.get_first_child():parent.remove(parent.get_first_child())

def card():
    b=box(True,10);b.add_css_class('card')
    return b

def scrolled(widget,height):
    sc=Gtk.ScrolledWindow(min_content_height=height,hexpand=True,vexpand=True)
    sc.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
    sc.set_child(widget)
    return sc

class Notebook(Gtk.ApplicationWindow):
    def __init__(self,app,db):
        super().__init__(application=app,title='Dinuu · Notebook',default_width=1070,default_height=790)
        self.db=db
        self.day=dt.date.today()
        self.mode=0
        self.timer=0
        self.dirty=False
        self.header=Gtk.HeaderBar()
        self.set_titlebar(self.header)
        self.header.pack_start(lab('Dinuu   /   Notebook','title'))
        self.status=lab('Local notebook','good')
        self.status.set_max_width_chars(26)
        self.header.pack_end(self.status)
        self.save_btn=btn('Save',self.flush);self.header.pack_end(self.save_btn)
        self.root=box(True,10)
        for side in ('start','end','top','bottom'):getattr(self.root,'set_margin_'+side)(18)
        self.set_child(scrolled(self.root,400))
        top=box()
        self.root.append(top)
        title=box(True,2);title.set_hexpand(True);top.append(title)
        title.append(lab('PERSONAL WORKSPACE','caption'))
        self.heading=lab('Notebook','big');title.append(self.heading)
        self.tabs=[]
        for i,name in enumerate(TABS):
            b=btn(name,lambda i=i:self.navigate(mode=i));b.set_valign(Gtk.Align.CENTER)
            top.append(b);self.tabs.append(b)
        nav=self.nav=box();self.root.append(nav)
        self.range=lab('','title',True);nav.append(self.range)
        self.calendar=Gtk.Calendar()
        pop=Gtk.Popover();pop.set_child(self.calendar)
        self.picker=Gtk.MenuButton(label='Pick date',popover=pop)
        pop.connect('show',self.calendar_open)
        self.calendar.connect('day-selected',self.calendar_select)
        nav.append(self.picker)
        nav.append(btn('Today',lambda:self.navigate(dt.date.today())))
        for offset,symbol in [(-7,'‹'),(7,'›')]:
            b=btn(symbol,lambda offset=offset:self.shift(offset))
            b.set_tooltip_text('Previous week' if offset<0 else 'Next week')
            nav.append(b)
        self.strip=box();self.strip.set_homogeneous(True);self.root.append(self.strip)
        self.body=box(False,15);self.body.set_size_request(750,-1);self.body.set_vexpand(True);self.root.append(self.body)
        self.error=lab('','error');self.error.set_visible(False);self.root.append(self.error)
        self.connect('close-request',self.closing)
        keys=Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed',self.key)
        self.add_controller(keys)
        self.build()

    def key(self,_,key,code,mods):
        if mods&Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key)==Gdk.KEY_s:
            self.flush();return True
        return False

    def calendar_open(self,*_):
        self.setting_date=True
        self.calendar.select_day(GLib.DateTime.new_local(self.day.year,self.day.month,self.day.day,12,0,0))
        self.setting_date=False

    def calendar_select(self,cal):
        if getattr(self,'setting_date',True):return
        d=cal.get_date()
        self.picker.popdown()
        self.navigate(dt.date(d.get_year(),d.get_month(),d.get_day_of_month()))

    def shift(self,days):
        try:self.navigate(self.day+days*DAY)
        except OverflowError:self.fail('Date out of range')

    def navigate(self,day=None,mode=None):
        if day and not 2<=day.year<=9998:return
        if not self.flush():return
        if day:self.day=day
        if mode is not None:self.mode=mode
        self.build()

    def build(self):
        self.start=self.day-self.day.weekday()*DAY
        self.end=self.start+6*DAY
        self.week=self.start.isoformat()
        self.datekey=self.week if self.mode else self.day.isoformat()
        self.heading.set_text(TABS[self.mode])
        self.range.set_text(self.start.strftime('%d %b')+' – '+self.end.strftime('%d %b %Y'))
        self.picker.set_label(self.day.strftime('%d %b %Y'))
        for i,b in enumerate(self.tabs):
            if i==self.mode:b.add_css_class('chosen')
            else:b.remove_css_class('chosen')
        clear(self.strip);clear(self.body)
        self.status.set_text('Local notebook')
        self.dots={}
        self.save_btn.set_visible(self.mode in (0,1))
        self.nav.set_visible(self.mode!=4);self.strip.set_visible(self.mode!=4)
        self.error.hide()
        if self.mode==4:
            self.library();return
        if self.mode in (0,3):
            for i in range(7):
                d=self.start+i*DAY
                b=btn('',lambda d=d:self.navigate(d),'chosen' if d==self.day else '')
                inner=box(True,1);b.set_child(inner)
                for text,style in [(d.strftime('%a').upper(),'muted'),(str(d.day),'title'),('·','good')]:
                    a=lab(text,style);a.set_xalign(.5);inner.append(a)
                self.dots[d.isoformat()]=a
                self.strip.append(b)
        else:
            self.days_count=lab('','muted',True);self.strip.append(self.days_count)
            self.summary=lab('','good',True);self.strip.append(self.summary)
        if self.mode==3:
            self.tasks_page();return
        self.refresh_days()
        if self.mode!=2:self.make_editor()
        right=box(True,12)
        right.set_size_request(315,-1)
        if self.mode==2:
            right.set_hexpand(True)
            right.set_halign(Gtk.Align.CENTER)
            right.set_size_request(550,-1)
        self.body.append(right)
        panel=card();right.append(panel)
        progress=box(False,12);panel.append(progress)
        self.ring=Gtk.Image(pixel_size=64);progress.append(self.ring)
        texts=box(True,3);texts.set_valign(Gtk.Align.CENTER);progress.append(texts)
        texts.append(lab('Weekly goals','title'))
        self.goal_count=lab('','muted');texts.append(self.goal_count)
        self.goal_rows=box(True,1)
        panel.append(scrolled(self.goal_rows,86))
        row=box();panel.append(row)
        self.goal_entry=Gtk.Entry(placeholder_text='Add a weekly goal…',hexpand=True,max_length=200)
        self.goal_entry.connect('activate',self.add_goal)
        self.goal_add=btn('Add',self.add_goal,'primary')
        row.append(self.goal_entry);row.append(self.goal_add)
        self.read_goals()
        if self.mode!=2:
            archive=card();right.append(archive)
            archive.append(lab('Notes from this week' if self.mode else 'Daily archive','title'))
            self.search=Gtk.SearchEntry(placeholder_text='Search daily notes or project')
            archive.append(self.search)
            self.results=box(True,3)
            archive.append(scrolled(self.results,80))
            self.search.connect('search-changed',self.find)
            self.find()

    def refresh_days(self):
        dates={r[0] for r in self.db.execute('SELECT day FROM notes WHERE kind=0 AND day BETWEEN ? AND ?',(self.week,self.end.isoformat()))}
        if self.mode:self.days_count.set_text(f'{len(dates)} / 7 days with notes')
        else:
            for k,dot in self.dots.items():dot.set_text('●' if k in dates else '·')

    def make_editor(self):
        edit=card();edit.set_spacing(7);edit.add_css_class('editor');edit.set_hexpand(True);self.body.append(edit)
        row=box();edit.append(row)
        row.append(lab('WEEK IN REVIEW' if self.mode else self.day.strftime('%A, %d %B').upper(),'caption',True))
        record=self.db.execute('SELECT title,project,focus,progress,next FROM notes WHERE kind=? AND day=?',(self.mode,self.datekey)).fetchone()
        title,project,*body=record or ('',PROJECTS[self.mode],'','','')
        self.project=Gtk.DropDown.new_from_strings(PROJECTS)
        self.project.set_selected(PROJECTS.index(project) if project in PROJECTS else 0)
        row.append(self.project)
        self.title_input=Gtk.Entry(placeholder_text='Give your note a title…',text=title)
        self.title_input.add_css_class('heading');edit.append(self.title_input)
        self.fields=[]
        prompts=['Wins this week','What slowed me down?','Next week’s priorities'] if self.mode else ['Main focus','Progress & learnings','Next step']
        for i,prompt in enumerate(prompts):
            edit.append(lab(prompt))
            t=Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR,left_margin=12,right_margin=12,top_margin=9,bottom_margin=9,pixels_below_lines=3)
            buf=t.get_buffer();buf.set_text(body[i]);self.fields.append(buf)
            edit.append(scrolled(t,70 if i==1 else 52))
            buf.connect('changed',self.changed)
        self.title_input.connect('changed',self.changed)
        self.project.connect('notify::selected',self.changed)
        footer=box();edit.append(footer)
        self.words=lab('','muted',True);footer.append(self.words)
        self.delete_btn=btn('Delete note',lambda:self.delete_note(self.mode,self.datekey),'danger')
        self.delete_btn.set_sensitive(bool(record));footer.append(self.delete_btn)
        self.count_words()

    def values(self):
        return [self.title_input.get_text(),PROJECTS[self.project.get_selected()]]+[b.get_text(*b.get_bounds(),True) for b in self.fields]

    def count_words(self):
        values=self.values()
        n=sum(len(s.split()) for s in [values[0],*values[2:]])
        self.words.set_text(f'{n} words   ·   Auto-save on this PC')

    def changed(self,*_):
        self.dirty=True;self.delete_btn.set_sensitive(True)
        self.status.set_text('Editing…')
        if self.timer:GLib.source_remove(self.timer)
        self.timer=GLib.timeout_add(500,self.autosave)

    def autosave(self):
        self.timer=0
        self.flush()
        return False

    def fail(self,e):
        self.error.set_text('Could not save · '+str(e))
        self.error.set_tooltip_text(str(e));self.error.show()
        self.status.set_text('Not saved')

    def flush(self):
        if self.timer:GLib.source_remove(self.timer);self.timer=0
        if not self.dirty:return True
        vals=self.values()
        try:
            with self.db:
                if any(v.strip() for v in [vals[0],*vals[2:]]):
                    self.db.execute('INSERT OR REPLACE INTO notes VALUES(?,?,?,?,?,?,?)',(self.mode,self.datekey,*vals))
                else:self.db.execute('DELETE FROM notes WHERE kind=? AND day=?',(self.mode,self.datekey))
        except sqlite3.Error as e:self.fail(e);return False
        self.dirty=False;self.error.hide();self.status.set_text('✓ Saved locally')
        self.delete_btn.set_sensitive(any(v.strip() for v in [vals[0],*vals[2:]]))
        self.count_words();self.refresh_days();self.find()
        return True

    def find(self,source=None):
        if self.mode>=2 or (source is not None and source!=self.search):return
        query=self.search.get_text().strip()
        sql='SELECT day,substr(title,1,120),project FROM notes WHERE kind=0'
        args=[]
        if self.mode:
            sql+=' AND day BETWEEN ? AND ?';args.extend([self.week,self.end.isoformat()])
        if query:
            sql+=" AND instr(lower(title||' '||project||' '||focus||' '||progress||' '||next||' '||day),lower(?))>0"
            args.append(query)
        clear(self.results)
        for key,title,project in self.db.execute(sql+' ORDER BY day DESC LIMIT 40',args):
            day=dt.date.fromisoformat(key)
            b=btn('',lambda d=day:self.navigate(d,0),'flat')
            col=box(True,3);b.set_child(col)
            col.append(lab(title or 'Untitled note'))
            col.append(lab(day.strftime('%d %b %Y')+'  ·  '+project,'muted'))
            self.results.append(b)
        if not self.results.get_first_child():self.results.append(lab('No matching notes' if query else 'No daily notes yet','muted'))

    def read_goals(self):
        clear(self.goal_rows)
        rows=list(self.db.execute('SELECT id,title,done FROM goals WHERE week=? ORDER BY id',(self.week,)))
        self.update_ring()
        for key,text,done in rows:
            check=Gtk.CheckButton(active=bool(done))
            title=lab(text,expand=True);title.set_wrap(True);title.set_lines(3)
            check.set_child(title);check.set_tooltip_text(text)
            check.connect('toggled',self.tick_goal,key)
            row=box();check.set_hexpand(True);row.append(check)
            delete=btn('×',lambda k=key,t=text:self.delete_goal(k,t),'danger')
            delete.set_tooltip_text('Delete goal');row.append(delete);self.goal_rows.append(row)
        if not rows:self.goal_rows.append(lab('What do you want to finish this week?','muted'))

    def update_ring(self):
        n,done=self.db.execute('SELECT count(*),coalesce(sum(done),0) FROM goals WHERE week=?',(self.week,)).fetchone()
        self.ratio=done/n if n else 0
        self.goal_count.set_text(f'{done} of {n} complete')
        if self.mode:self.summary.set_text(f'{done} / {n} goals complete')
        # Render only on a goal change. No animation or idle draw loop.
        surface=cairo.ImageSurface(cairo.FORMAT_ARGB32,128,128)
        cr=cairo.Context(surface)
        cr.scale(2,2)
        cr.translate(32,32)
        cr.set_line_width(6)
        for fraction,color in [(1,(.26,.26,.34)),(self.ratio,(.47,.87,.76))]:
            cr.set_source_rgb(*color);cr.arc(0,0,27,-math.pi/2,-math.pi/2+math.tau*fraction);cr.stroke()
        cr.set_source_rgb(.95,.95,1);cr.set_font_size(13)
        text=f'{self.ratio:.0%}'
        cr.move_to(-cr.text_extents(text)[2]/2,4);cr.show_text(text)
        surface.flush()
        data=GLib.Bytes.new(bytes(surface.get_data()))
        texture=Gdk.MemoryTexture.new(128,128,Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,data,surface.get_stride())
        self.ring.set_from_paintable(texture)
        self.ring.set_tooltip_text(text+' complete')

    def add_goal(self,*_):
        title=self.goal_entry.get_text().strip()
        if not title or not self.flush():return
        try:
            with self.db:self.db.execute('INSERT INTO goals(week,title) VALUES(?,?)',(self.week,title))
        except sqlite3.Error as e:self.fail(e);return
        self.goal_entry.set_text('');self.error.hide();self.read_goals()
        self.status.set_text('✓ Saved locally');self.goal_entry.grab_focus()

    def tick_goal(self,check,key):
        try:
            with self.db:self.db.execute('UPDATE goals SET done=? WHERE id=?',(int(check.get_active()),key))
        except sqlite3.Error as e:
            self.fail(e);self.read_goals();return
        self.update_ring()
        if not self.dirty:self.error.hide();self.status.set_text('✓ Saved locally')

    def confirm_delete(self,description,action):
        dialog=Gtk.Window(title='Confirm deletion',transient_for=self,modal=True,default_width=410,resizable=False)
        panel=card();dialog.set_child(panel)
        panel.append(lab('Delete permanently?','title'))
        panel.append(Gtk.Label(label=description,wrap=True,xalign=0,max_width_chars=46))
        buttons=box();buttons.set_halign(Gtk.Align.END);panel.append(buttons)
        cancel=btn('Cancel',dialog.destroy);buttons.append(cancel)
        def accept():
            dialog.destroy()
            try:
                if self.flush():action()
            except sqlite3.Error as e:self.fail(e)
        buttons.append(btn('Delete',accept,'danger'))
        dialog.set_default_widget(cancel);dialog.present();cancel.grab_focus()

    def delete_note(self,kind,key):
        def remove():
            with self.db:self.db.execute('DELETE FROM notes WHERE kind=? AND day=?',(kind,key))
            if self.mode==4:self.list_notes()
            else:self.build()
            self.status.set_text('Note deleted')
        prefix='Weekly note starting ' if kind else 'Daily note for '
        self.confirm_delete(prefix+key+' will be removed. Tasks and goals stay unchanged.',remove)

    def delete_goal(self,key,text):
        def remove():
            with self.db:self.db.execute('DELETE FROM goals WHERE id=?',(key,))
            self.read_goals()
        self.confirm_delete('Remove this weekly goal?\n'+text,remove)

    def library(self):
        panel=card();panel.set_hexpand(True);self.body.append(panel)
        bar=box();panel.append(bar)
        self.query=Gtk.SearchEntry(placeholder_text='Search titles, text, projects or dates',hexpand=True)
        self.kind=Gtk.DropDown.new_from_strings(['All notes','Daily','Weekly'])
        bar.append(self.query);bar.append(self.kind)
        self.archive=box(True,5);panel.append(scrolled(self.archive,240))
        foot=box();panel.append(foot)
        self.result_count=lab('','muted',True);foot.append(self.result_count)
        self.prev=btn('Previous',lambda:self.list_notes(self.offset-30))
        self.more=btn('Next',lambda:self.list_notes(self.offset+30))
        foot.append(self.prev);foot.append(self.more)
        self.query.connect('search-changed',lambda *_:self.list_notes())
        self.kind.connect('notify::selected',lambda *_:self.list_notes())
        self.list_notes()

    def list_notes(self,offset=0):
        if self.mode!=4:return
        where=' WHERE 1=1';args=[]
        kind=self.kind.get_selected()
        if kind:where+=' AND kind=?';args.append(kind-1)
        text=self.query.get_text().strip()
        if text:
            where+=" AND instr(lower(day||' '||project||' '||title||' '||focus||' '||progress||' '||next),lower(?))>0"
            args.append(text)
        n=self.db.execute('SELECT count(*) FROM notes'+where,args).fetchone()[0]
        self.offset=min(max(0,offset),max(0,(n-1)//30*30))
        clear(self.archive)
        sql="SELECT kind,day,project,substr(title,1,120),substr(trim(focus||' '||progress||' '||next),1,140) FROM notes"
        for k,d,project,title,preview in self.db.execute(sql+where+' ORDER BY day DESC,kind LIMIT 30 OFFSET ?',args+[self.offset]):
            row=box();self.archive.append(row)
            b=btn('',lambda k=k,d=d:self.navigate(dt.date.fromisoformat(d),k),'flat')
            b.set_hexpand(True);col=box(True,3);b.set_child(col);row.append(b)
            col.append(lab(('Weekly' if k else 'Daily')+'   ·   '+d+'   ·   '+project,'good'))
            col.append(lab(title or 'Untitled note','title'))
            if preview:col.append(lab(' '.join(preview.split()),'muted'))
            row.append(btn('Delete',lambda k=k,d=d:self.delete_note(k,d),'danger'))
        if not n:self.archive.append(lab('No matching notes' if text else 'Your saved notes will appear here.','muted'))
        self.result_count.set_text(f'{self.offset+1}–{min(n,self.offset+30)} of {n}' if n else '0 notes')
        self.prev.set_sensitive(self.offset>0);self.more.set_sensitive(n>self.offset+30)
        self.archive.get_parent().get_vadjustment().set_value(0)

    def tasks_page(self):
        panel=card();panel.set_hexpand(True);self.body.append(panel)
        first=box();panel.append(first)
        first.append(lab(self.day.strftime('%A, %d %B'),'title',True))
        self.task_count=lab('','good');first.append(self.task_count)
        self.task_entry=Gtk.Entry(placeholder_text='What do you need to do?',max_length=200)
        panel.append(self.task_entry)
        row=box();panel.append(row)
        self.repeat=Gtk.DropDown.new_from_strings(['Once','Daily'])
        self.alert=Gtk.DropDown.new_from_strings(['No reminder','Notification','Alarm + notification'])
        row.append(self.repeat);row.append(self.alert)
        now=dt.datetime.now()+dt.timedelta(minutes=10)
        self.hour=Gtk.SpinButton.new_with_range(0,23,1)
        self.minute=Gtk.SpinButton.new_with_range(0,59,1)
        for field,value in [(self.hour,now.hour),(self.minute,now.minute)]:
            field.set_wrap(True);field.set_numeric(True)
            field.connect('output',self.format_time);field.set_value(value);field.set_sensitive(False)
        row.append(self.hour);row.append(lab(':'));row.append(self.minute)
        self.alert.connect('notify::selected',self.alert_changed)
        row.append(lab('24 h','muted',True))
        self.task_add=btn('Add task',self.add_task,'primary');row.append(self.task_add)
        self.task_entry.connect('activate',self.add_task)
        panel.append(lab('Local time  ·  Daily tasks repeat from this date. Complete a task to skip its reminder for the day.','muted'))
        self.task_rows=box(True,5);panel.append(scrolled(self.task_rows,175))
        self.read_tasks()

    def format_time(self,spin):
        spin.set_text(f'{spin.get_value_as_int():02}')
        return True

    def alert_changed(self,*_):
        for field in (self.hour,self.minute):field.set_sensitive(bool(self.alert.get_selected()))

    def add_task(self,*_):
        title=self.task_entry.get_text().strip()
        if not title:self.task_entry.grab_focus();return
        daily=int(self.repeat.get_selected()==1)
        alert=self.alert.get_selected()
        self.hour.update();self.minute.update()
        at=f'{self.hour.get_value_as_int():02}:{self.minute.get_value_as_int():02}' if alert else None
        day=self.day.isoformat()
        if at and not daily and day+' '+at<=dt.datetime.now().strftime('%Y-%m-%d %H:%M'):
            self.fail('Choose a future date and time.');return
        try:
            with self.db:
                key=self.db.execute('INSERT INTO tasks(day,title,daily,alarm,sound) VALUES(?,?,?,?,?)',
                                    (day,title,daily,at,int(alert==2))).lastrowid
                if at:reminders.schedule(key,day,at,daily)
        except (sqlite3.Error,OSError,subprocess.SubprocessError) as e:
            self.fail('Reminder unavailable. Check your desktop session.' if at else str(e));return
        self.task_entry.set_text('');self.error.hide();self.status.set_text('✓ Task saved')
        self.read_tasks();self.task_entry.grab_focus()

    def read_tasks(self):
        clear(self.task_rows)
        day=self.day.isoformat()
        rows=list(self.db.execute("""SELECT id,title,daily,alarm,sound,completed.task IS NOT NULL
            FROM tasks LEFT JOIN completed ON completed.task=tasks.id AND completed.day=?
            WHERE tasks.day=? OR (daily=1 AND tasks.day<=?)
            ORDER BY completed.task IS NOT NULL,alarm IS NULL,alarm,id""",(day,day,day)))
        self.task_count.set_text(f'{sum(r[-1] for r in rows)} of {len(rows)} complete')
        for date,dot in self.dots.items():
            active=self.db.execute('SELECT 1 FROM tasks WHERE day=? OR (daily=1 AND day<=?) LIMIT 1',(date,date)).fetchone()
            dot.set_text('●' if active else '·')
        if not rows:self.task_rows.append(lab('No tasks for this date yet.','muted'))
        for key,title,daily,at,sound,done in rows:
            row=box();self.task_rows.append(row)
            check=Gtk.CheckButton(active=bool(done),hexpand=True)
            check.set_child(lab(title,expand=True));check.set_tooltip_text(title)
            check.connect('toggled',self.tick_task,key,day);row.append(check)
            if daily:row.append(lab('Daily','good'))
            if at:row.append(lab(('Alarm  ' if sound else 'Notify  ')+at,'muted'))
            row.append(btn('Delete',lambda k=key,t=title,r=daily,a=at:self.delete_task(k,t,r,a),'danger'))

    def tick_task(self,check,key,day):
        try:
            with self.db:
                if check.get_active():self.db.execute('INSERT OR IGNORE INTO completed VALUES(?,?)',(key,day))
                else:self.db.execute('DELETE FROM completed WHERE task=? AND day=?',(key,day))
        except sqlite3.Error as e:self.fail(e)
        self.read_tasks()

    def delete_task(self,key,title,daily,at):
        def remove():
            with self.db:self.db.execute('DELETE FROM tasks WHERE id=?',(key,))
            if at:reminders.cancel(key)
            self.read_tasks()
        self.confirm_delete(('Delete this entire daily series, including its reminders and completion history?' if daily else 'Delete this task and its reminder?')+'\n'+title,remove)

    def closing(self,*_):
        if not self.flush():return True
        self.db.close()
        return False

def start(app):
    if app.get_active_window():app.get_active_window().present();return
    Gtk.Settings.get_default().set_property('gtk-application-prefer-dark-theme',True)
    css=Gtk.CssProvider();css.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,800)
    try:window=Notebook(app,connect())
    except (OSError,sqlite3.Error) as e:
        window=Gtk.ApplicationWindow(application=app,title='Dinuu · Notebook')
        window.set_child(lab('Notebook unavailable · '+str(e),'error'))
    window.present()

if __name__=='__main__':
    os.umask(0o077)
    GLib.set_application_name('Dinuu Notebook')
    app=Gtk.Application(application_id='local.dinuu.Notebook')
    app.connect('activate',start)
    app.run([])
