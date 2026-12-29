import traceback,sys
from gi.repository import GLib,Gtk
def exercise(w,app):
    def steps():
        yield 1200
        print('Home',len(w.pane.items),'window',w.get_width(),w.get_height(),'minimum',w.measure(Gtk.Orientation.HORIZONTAL,-1).minimum,w.measure(Gtk.Orientation.VERTICAL,-1).minimum,flush=True)
        assert w.pane.display
        import __main__ as m
        from gi.repository import Gdk
        def descend(wid):
            yield wid
            for child in wid:yield from descend(child)
        w.main_menu(w.hamburger);yield 100
        for child in w.hamburger:
            if isinstance(child,Gtk.Popover):child.popdown()
        w.preferences();yield 120
        dialog=next(d for d in Gtk.Window.list_toplevels() if d.get_title()=='Dinuu Preferences')
        click=next(x for x in descend(dialog) if isinstance(x,Gtk.DropDown))
        for i in (1,0,1,0):
            click.set_selected(i);assert w.settings['click']==('single' if i==0 else 'double')
        dialog.destroy()
        w.pane.go('Trash');yield 1100
        p=w.pane
        assert not p.error,p.error
        print('Trash entries:',len(p.items),'grid:',p.grid,flush=True)
        if p.items:
            def loaded(pic):
                return pic.picture is not None and pic.picture.get_paintable() is not None
            pics=[l.pic for l in descend(p.view) if hasattr(l,'pic')]
            print('Loaded pictures:',sum(loaded(i) for i in pics),len(pics),flush=True)
            if any(e[0].mime=='image/png' for e in p.items):assert any(loaded(i) for i in pics)
            p.view.scroll_to(len(p.display)-1,Gtk.ListScrollFlags.NONE,None);yield 750
            if all(e[0].mime=='image/png' for e in p.items):
                pics=[l.pic for l in descend(p.view) if hasattr(l,'pic')]
                print('After scroll:',sum(loaded(i) for i in pics),flush=True)
            p.view.scroll_to(0,Gtk.ListScrollFlags.NONE,None);yield 250
            p.selection.select_item(0,True);yield 350
            assert not w.commands['Move to Trash'].get_sensitive()
            assert w.erase_btn.get_sensitive()
            w.remove();yield 80
            dialog=next(d for d in Gtk.Window.list_toplevels() if d.get_title()=='Delete permanently')
            dialog.destroy()
            assert p.place=='Trash'
            w.restore();yield 80
            dialog=next(d for d in Gtk.Window.list_toplevels() if d.get_title()=='Restore')
            dialog.destroy()
            assert p.place=='Trash'
            print('PASS single/double click, Trash delete and restore dialogs',flush=True)
            print('Preview',w.panel.get_width(),w.stage_area.get_width(),w.stage_area.get_height(),flush=True)
            assert w.stage_area.get_width()>200
            width=w.panel.get_width()
            p.selection.unselect_all();yield 200
            assert width==w.panel.get_width()
        class Wheel:
            def get_current_event_state(self):return Gdk.ModifierType.CONTROL_MASK
        p.zoom(0);n=p.pixels()
        assert p.wheel(Wheel(),0,-1) and p.pixels()>n
        yield 300
        p.zoom(0);assert p.pixels()==n
        w.toggle_preview();assert not w.panel.get_visible()
        w.toggle_preview();assert w.panel.get_visible()
        w.pane.go(m.QUICK[0][1]);yield 800
        w.pane.view.grab_focus()
        class Forward:
            def forward(self,t):return False
        assert w.quick_type(Forward(),Gdk.KEY_f,0,0)
        assert w.pane.search.get_text()=='f'
        w.pane.search.set_text('front');yield 300
        assert w.pane.first()[0].name=='frontend'
        if w.pane.grid:w.pane.swap_view()
        w.pane.zoom(1);yield 100
        assert w.pane.pixels()==40
        w.pane.zoom(0);yield 120
        assert w.pane.pixels()==32
        w.pane.search.set_text('frontend');yield 300
        assert w.pane.display[0][0].name=='frontend'
        w.pane.selection.select_item(0,True);w.stage()
        assert w.clip[0].name=='frontend'
        w.menu(w.pane.title,1,1)
        popup=w.pane.title.get_last_child()
        assert isinstance(popup,Gtk.Popover)
        yield 100
        if popup.get_visible():popup.popdown()
        yield 250
        w.preferences();yield 150
        for dialog in Gtk.Window.list_toplevels():
            if dialog.get_transient_for()==w:dialog.destroy()
        w.pane.swap_view();yield 250
        w.split();yield 750
        assert w.tab.get_last_child().place==m.DL
        w.activate_pane(w.tab.get_last_child());w.split();w.new_tab('Workspace');yield 700
        w.close_tab(w.tab);yield 200
        assert len(w.tabs)==1
        w.pane.go('Workspace');yield 600
        print("PASS navigation filter grid split and tabs",flush=True)
    seq=steps()
    def step():
        try:GLib.timeout_add(next(seq),step)
        except StopIteration:app.quit()
        except Exception:traceback.print_exc();app.quit()
        return False
    step()
