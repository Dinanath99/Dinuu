"""Schedule only requested alarms, without a permanently running Python process."""
import datetime as dt
import os
from pathlib import Path
import sqlite3
import subprocess as sp
import sys

ROOT=Path.home()/'.local/share/dinuu/notebook'
FILE=ROOT/'journal.sqlite3'
LAUNCH=Path.home()/'.config/autostart/dinuu-reminders.desktop'
SCRIPT=Path(__file__).resolve()
SOUND='/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga'

def unit(key):
    return 'dinuu-alarm-'+str(int(key))

def run(*args):
    return sp.run(args,check=True,capture_output=True,timeout=5)

def enable_login():
    # A minimal login hook restores only still-active, user-created timers.
    content=('[Desktop Entry]\nType=Application\nName=Dinuu reminders\n'
             f'Exec=/usr/bin/python3 -I "{SCRIPT}" restore\nTerminal=false\n')
    LAUNCH.parent.mkdir(parents=True,exist_ok=True)
    if LAUNCH.is_symlink():raise OSError('Invalid reminder launcher')
    if LAUNCH.exists():
        if LAUNCH.read_text()!=content:raise OSError('Another reminder launcher already exists')
    else:
        with LAUNCH.open('x') as f:f.write(content)

def schedule(key,day,at,daily):
    enable_login()
    if daily:
        when='*-*-* '+at+':00'
    else:
        when=day+' '+at+':00'
    run('/usr/bin/systemd-run','--user','--quiet','--collect','--unit='+unit(key),
        '--on-calendar='+when,'--timer-property=AccuracySec=1s',
        '--timer-property=RemainAfterElapse=no','/usr/bin/python3','-I',str(SCRIPT),'fire',str(key))

def cancel(key):
    try:run('/usr/bin/systemctl','--user','stop',unit(key)+'.timer')
    except (OSError,sp.SubprocessError):pass  # Missing/deleted rows also block delivery.

def restore(db):
    now=dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    for key,day,at,daily in db.execute("""SELECT id,day,alarm,daily FROM tasks
                WHERE alarm IS NOT NULL AND (daily=1 OR day||' '||alarm > ?)""",(now,)):
        try:
            if run('/usr/bin/systemctl','--user','show','-p','ActiveState','--value',unit(key)+'.timer').stdout.strip()==b'active':continue
        except (OSError,sp.SubprocessError):pass
        try:schedule(key,day,at,daily)
        except (OSError,sp.SubprocessError) as e:print('Could not restore',unit(key),e,file=sys.stderr)

def deliver(title,sound):
    try:run('/usr/bin/notify-send','--app-name=Dinuu','--icon=alarm-symbolic',
            '--urgency=normal','--','Dinuu · Task reminder',title)
    except (OSError,sp.SubprocessError) as e:print('Notification failed',e,file=sys.stderr)
    if sound:
        try:sp.run(['/usr/bin/paplay',SOUND],check=True,timeout=15)
        except (OSError,sp.SubprocessError) as e:print('Alarm sound failed',e,file=sys.stderr)

def fire(db,key,now=None):
    now=now or dt.datetime.now()
    today=now.date().isoformat()
    with db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("""SELECT title,sound,alarm FROM tasks
             WHERE id=? AND alarm IS NOT NULL AND (day=? OR (daily=1 AND day<=?))
             AND last_sent IS NOT ? AND NOT EXISTS
             (SELECT 1 FROM completed WHERE task=tasks.id AND day=?)""",
             (key,today,today,today,today)).fetchone()
        if not row:return
        title,sound,at=row
        if at>now.strftime('%H:%M'):return
        db.execute('UPDATE tasks SET last_sent=? WHERE id=?',(today,key))
    deliver(title,sound)

if __name__=='__main__' and FILE.is_file() and FILE.resolve()==FILE:
    os.umask(0o077)
    db=sqlite3.connect(FILE,timeout=5)
    if sys.argv[1]=='restore':restore(db)
    elif sys.argv[1]=='fire':fire(db,int(sys.argv[2]))
    db.close()
