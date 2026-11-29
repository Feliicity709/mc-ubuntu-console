import base64
from collections import OrderedDict
import uuid
import ctypes
import json
import math
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlencode


class Completion:
    def __init__(self, app):
        self.app = app
        self.entry = e = app.command_entry
        self.box = tk.Listbox(app.console, activestyle='none', bg='#20382e', fg='#e9f5ea',
                              selectbackground='#42694c', font=('Consolas', 11), exportselection=False)
        self.box.bind('<ButtonRelease-1>', self.click)
        self.pending = None
        self.serial = 0
        self.span = None
        self.task = False
        e.bind('<Tab>', self.tab)
        e.bind('<Escape>', lambda _: self.hide() or 'break')
        for key, step in [('Up', -1), ('Down', 1)]:
            e.bind('<'+key+'>', lambda _, step=step: self.move(step))
        e.bind('<KeyRelease>', self.key)
        e.bind('<ButtonRelease-1>', lambda _: self.schedule())
        e.bind('<FocusOut>', lambda _: app.root.after_idle(self.focus))
        app.command.trace_add('write', lambda *_: self.schedule())

    def focus(self):
        if self.app.root.focus_get() not in (self.entry, self.box):
            self.hide()

    def hide(self):
        self.serial += 1
        self.span = None
        self.box.place_forget()
        if self.pending:
            self.app.root.after_cancel(self.pending)
            self.pending = None

    def key(self, event):
        if event.keysym in ('Left','Right','Home','End'):
            self.schedule()

    def schedule(self):
        self.hide()
        if self.app.command.get():
            self.pending = self.app.root.after(100, self.fetch)

    def tab(self, _):
        if self.span:
            self.accept()
        else:
            self.hide()
            self.fetch()
        return 'break'

    def fetch(self):
        self.pending = None
        a = self.app
        if (not a.remote or not a.server or a.tabs.select() != str(a.console) or
                a.state.get('phase') != 'running' or not self.entry.winfo_ismapped()):
            return
        if self.task:
            self.pending = a.root.after(60, self.fetch)
            return
        remote, path, serial, gen = a.remote, a.endpoint('complete'), self.serial, a.generation
        line, cursor = a.command.get(), self.entry.index('insert')
        # Tk 8.6 on Windows can count a non-BMP character as two positions.
        before = str(self.entry.tk.call('string','range',line,0,cursor-1))
        self.task = True

        def finish(data):
            self.task = False
            if (gen != a.generation or serial != self.serial or not data or a.command.get()!=line
                    or self.entry.index('insert')!=cursor or a.tabs.select()!=str(a.console)):
                return
            items = data.get('items', [])
            if not items:
                return
            self.span = (data['start'], data['end'])
            self.box.delete(0, 'end')
            for item in items:
                self.box.insert('end', item)
            self.box.selection_set(0)
            self.box.activate(0)
            x = self.entry.winfo_rootx() - a.console.winfo_rootx()
            y = self.entry.winfo_rooty() - a.console.winfo_rooty()
            self.box.configure(height=min(6,len(items)), width=max(18,min(55,max(map(len,items))+2)))
            self.box.place(x=x, y=y-2, anchor='sw')
            self.box.lift()

        def failed(error):
            finish(None)
            if serial == self.serial and gen == a.generation:
                a.status.set('指令补全暂不可用 · '+str(error))

        a.background(lambda: remote.call(path, {'text':line, 'cursor':len(before)}), finish, failed)

    def move(self, step):
        if not self.span:
            return self.app.recall_command(step)
        i = (self.box.index('active')+step) % self.box.size()
        self.box.activate(i)
        self.box.selection_clear(0,'end')
        self.box.selection_set(i)
        self.box.see(i)
        return 'break'

    def click(self, event):
        self.box.activate(self.box.nearest(event.y))
        self.accept()
        return 'break'

    def accept(self):
        if self.span:
            a,b = self.span
            line = self.app.command.get()
            prefix=line[:a]+self.box.get('active')
            self.app.command.set(prefix+line[b:])
            self.entry.icursor(self.entry.tk.call('string','length',prefix))
            self.entry.focus_set()
            self.hide()


class LiveMap:
    def __init__(self, app, parent):
        self.app=app
        self.frame=ttk.Frame(parent)
        bar=ttk.Frame(self.frame)
        bar.pack(fill='x',pady=(4,5))
        self.dimension=tk.StringVar(value='minecraft:overworld')
        self.dims=ttk.Combobox(bar,textvariable=self.dimension,width=21,state='readonly',
                               values=['minecraft:overworld','minecraft:the_nether','minecraft:the_end'])
        self.dims.pack(side='left')
        self.dims.bind('<<ComboboxSelected>>',self.change_dim)
        self.follow=tk.StringVar(value='出生点')
        self.people=ttk.Combobox(bar,textvariable=self.follow,width=14,state='readonly',values=['出生点','自由浏览'])
        self.people.pack(side='left',padx=5)
        self.people.bind('<<ComboboxSelected>>',lambda _:self.camera_changed())
        for label,delta in [('−',-1),('＋',1)]:
            ttk.Button(bar,text=label,width=3,command=lambda delta=delta:self.zoom(delta)).pack(side='left')
        self.note=tk.StringVar(value='等待读取实时地图')
        ttk.Label(self.frame,textvariable=self.note).pack(anchor='w')
        self.canvas=tk.Canvas(self.frame,bg='#192b28',highlightthickness=0,height=1)
        self.canvas.pack(fill='both',expand=True,pady=(5,0))
        self.canvas.bind('<Configure>',lambda _:self.layout_changed())
        self.canvas.bind('<MouseWheel>',lambda e:self.zoom(1 if e.delta>0 else -1))
        self.canvas.bind('<ButtonPress-1>',self.press)
        self.canvas.bind('<B1-Motion>',self.drag)
        self.canvas.bind('<ButtonRelease-1>',self.release)
        self.tiles={}
        self.saved=OrderedDict()
        self.live_pixels=OrderedDict()
        self.epoch=0
        self.disk_busy=False
        self.disk_next=0
        self.visible_bounds=None
        self.spawn_known=False
        self.sent=None
        self.can_move=None
        self.move_busy=False
        self.move_after=None
        self.world_session=None
        self.disk_error=''
        self.read_issues={}
        self.issue_label=ttk.Label(bar,foreground='#884527')
        self.markers={}
        self.motion={}
        self.dim=None
        self.center=(0,0)
        self.scale=4
        self.anchor=None
        self.active=False
        self.stream=None
        self.timer=None
        self.precise=False
        self.retry=0
        self.available=()
        self.last_frame=0
        self.last_note=0
        self.deadline=0

    def change_dim(self,_):
        self.follow.set('自由浏览')
        self.center=(0,0)
        self.switch_dimension(self.dimension.get())
        self.layout_changed()
        self.camera_changed()

    def press(self,e):
        self.anchor=(e.x,e.y,self.center)

    def drag(self,e):
        if not self.anchor:return
        x,y,(cx,cz)=self.anchor
        if abs(x-e.x)+abs(y-e.y)<=3 and self.follow.get()!='自由浏览':
            return
        self.follow.set('自由浏览')
        self.center=(cx+(x-e.x)/self.scale,cz+(y-e.y)/self.scale)
        self.layout_changed()
        self.schedule_move()

    def release(self,e):
        if self.anchor and abs(e.x-self.anchor[0])+abs(e.y-self.anchor[1])>3:
            self.drag(e)
            self.schedule_move()
        self.anchor=None

    def zoom(self,step):
        self.scale=max(1,min(10,self.scale+step))
        self.visible_bounds=None
        self.redraw(rebuild=True)
        self.layout_changed()

    def show(self,visible):
        if visible==self.active:return
        self.active=visible
        if visible:
            if os.name=='nt':
                self.precise=ctypes.windll.winmm.timeBeginPeriod(1)==0
            self.layout_changed()
            self.deadline=time.monotonic()
            self.frame_tick()
        else:
            self.stop_stream()
            self.epoch+=1
            self.disk_busy=False
            self.clear_markers()
            self.live_pixels.clear()
            self.visible_bounds=None
            if self.timer:self.app.root.after_cancel(self.timer)
            self.timer=None
            if self.precise:
                ctypes.windll.winmm.timeEndPeriod(1)
                self.precise=False

    def reset(self):
        self.dimension.set('minecraft:overworld')
        self.follow.set('出生点')
        self.center=(0,0)
        self.world_session=None
        self.available=()
        self.people.configure(values=['出生点','自由浏览'])
        self.restart()

    def stop_stream(self):
        if self.move_after:
            self.app.root.after_cancel(self.move_after)
            self.move_after=None
        self.can_move=None
        self.move_busy=False
        self.sent=None
        if self.stream:
            self.stream[0].set()
            self.stream=None

    def clear_markers(self):
        for pair in self.markers.values():
            for item in pair:self.canvas.delete(item)
        self.markers.clear()
        self.motion.clear()

    def switch_dimension(self,dim):
        if self.dim==dim:return
        self.epoch+=1
        self.disk_busy=False
        self.disk_next=0
        self.disk_error=''
        self.read_issues.clear()
        self.issue_label.pack_forget()
        self.canvas.delete('terrain')
        self.tiles.clear()
        self.saved.clear()
        self.live_pixels.clear()
        self.live_center=None
        self.clear_markers()
        self.visible_bounds=None
        self.dim=dim
        self.dimension.set(dim)
        self.spawn_known=False

    def restart(self):
        self.stop_stream()
        self.dim=None
        self.switch_dimension(self.dimension.get())
        self.last_frame=0
        self.retry=0
        self.note.set('正在读取存档地形…')
        if self.active:
            self.layout_changed()
            self.camera_changed()

    def camera(self):
        mode=self.follow.get()
        # Player and spawn targets are positioned by the game.
        x,z=(math.floor(v/16) for v in self.center) if mode=='自由浏览' else (0,0)
        return dict(dimension=self.dimension.get(),x=max(-1875000,min(1875000,x)),z=max(-1875000,min(1875000,z)),radius=4,
                    follow={'出生点':'@spawn','自由浏览':''}.get(mode,mode))

    def schedule_move(self):
        if self.active and self.move_after is None:
            self.move_after=self.app.root.after(80,self.camera_changed)

    def camera_changed(self):
        if self.move_after:self.app.root.after_cancel(self.move_after)
        self.move_after=None
        if not self.active or not self.app.remote or not self.app.server:return
        if not self.stream:
            if self.app.state.get('phase')=='running':self.connect()
            return
        camera=self.camera()
        if self.sent==camera or self.can_move is None or self.move_busy:return
        if not self.can_move:
            self.stop_stream()
            self.connect()
            return
        stream=self.stream
        self.move_busy=True
        remote=self.app.remote
        path=self.app.endpoint('viewport')
        payload={**camera,'viewer':self.viewer}
        def done(_):
            if self.stream is stream:
                self.move_busy=False
                self.sent=camera
                self.schedule_move()
        def failed(error):
            if self.stream is stream:
                self.stop_stream()
                self.retry=time.monotonic()+.5
                self.note.set('正在恢复实时地图 · '+str(error))
        self.app.background(lambda:remote.call(path,payload),done,failed)

    def layout_changed(self):
        self.redraw()
        bounds=self.bounds()
        if bounds!=self.visible_bounds:
            self.visible_bounds=bounds
            self.read_issues={k:v for k,v in self.read_issues.items() if k in bounds}
            self.display_issues()
            for key in self.tiles.keys()-bounds:self.remove_tile(key)
            for key in bounds-self.tiles.keys():self.paint(key)
            self.disk_next=0

    def bounds(self):
        x,z=self.center
        dx=self.canvas.winfo_width()/(32*self.scale)
        dz=self.canvas.winfo_height()/(32*self.scale)
        return {(i,j) for i in range(math.floor(x/16-dx),math.floor(x/16+dx)+1)
                     for j in range(math.floor(z/16-dz),math.floor(z/16+dz)+1)
                     if max(abs(i),abs(j))<=1875000}

    def display_issues(self):
        if not self.read_issues:
            self.issue_label.pack_forget()
            return
        coord,(_,reason)=next(iter(self.read_issues.items()))
        self.issue_label.configure(text=f'区块 {coord} 读取异常 · {reason}')
        if not self.issue_label.winfo_manager():
            self.issue_label.pack(side='left',padx=6)

    def disk(self,now):
        if self.disk_busy or now<self.disk_next or not self.app.remote or not self.app.server:return
        bounds=self.visible_bounds or self.bounds()
        due=[k for k in bounds if k not in self.saved or self.saved[k][2]<=now]
        need_spawn=self.follow.get()=='出生点' and not self.spawn_known and not self.last_frame
        if not due and not need_spawn:
            self.disk_next=now+1
            return
        cx,cz=(v/16 for v in self.center)
        due.sort(key=lambda k:(k in self.saved,max(abs(k[0]-cx),abs(k[1]-cz))))
        batch=due[:32]
        remote,path,epoch=self.app.remote,self.app.endpoint('terrain'),self.epoch
        dim=self.dim or self.dimension.get()
        payload={'dimension':dim,'tiles':[[x,z,self.saved.get((x,z),('',None,0))[0]] for x,z in batch],'spawn':need_spawn}
        self.disk_busy=True
        def receive(data):
            if epoch!=self.epoch:return
            self.disk_busy=False
            self.disk_error=''
            self.disk_next=time.monotonic()+.05
            refresh=time.monotonic()+8
            # Retain the old image while an incompletely written region is retried.
            for k in batch:
                token,raw,_=self.saved.get(k,('',None,0))
                self.saved[k]=(token,raw,refresh)
                self.saved.move_to_end(k)
            issues={(x,z):reason for x,z,reason in data.get('issues',())}
            for k in batch:
                if k in issues and k in (self.visible_bounds or ()):
                    count=self.read_issues.get(k,(0,''))[0]+1
                    self.read_issues[k]=(count,issues[k])
                    token,raw,_=self.saved[k]
                    self.saved[k]=(token,raw,time.monotonic()+min(120,8*2**min(count-1,4)))
                else:
                    self.read_issues.pop(k,None)
            self.display_issues()
            for x,z,token in data.get('pending',()):
                self.saved[x,z]=(token,None,refresh)
                self.paint((x,z))
            for x,z in data['missing']:
                self.saved[x,z]=('',None,refresh)
                self.paint((x,z))
            for x,z,token,pixels in data['tiles']:
                self.saved[x,z]=(token,base64.b64decode(pixels),refresh)
                live_center=getattr(self,'live_center',None)
                if live_center and max(abs(x-live_center[0]),abs(z-live_center[1]))>4:
                    self.live_pixels.pop((x,z),None)
                self.paint((x,z))
            while len(self.saved)>max(4096,len(bounds)):
                self.saved.popitem(last=False)
            if data.get('dimensions') and not self.last_frame:
                self.dims.configure(values=data['dimensions'])
            if need_spawn and data.get('spawn') and self.follow.get()=='出生点' and self.anchor is None and not self.last_frame:
                self.center=tuple(data['spawn'])
                self.spawn_known=True
                self.layout_changed()
            if not self.last_frame:
                self.note.set('存档地形 · 自动刷新    X %.0f    Z %.0f'%self.center)
        def failed(error):
            if epoch==self.epoch:
                self.disk_busy=False
                self.disk_error=str(error)
                self.disk_next=time.monotonic()+10
                self.note.set('存档地形读取失败 · '+self.disk_error)
        self.app.background(lambda:remote.call(path,payload),receive,failed)

    def connect(self):
        remote=self.app.remote
        stop=threading.Event()
        inbox=queue.Queue(maxsize=256)
        self.stream=(stop,inbox)
        self.viewer=uuid.uuid4().hex
        self.sent=self.camera()
        self.can_move=None
        params={**self.sent,'viewer':self.viewer}
        path='/api/'+self.app.endpoint('live?'+urlencode(params))
        def post(message):
            while not stop.is_set():
                try:inbox.put(message,timeout=.2);return
                except queue.Full:pass
        def read():
            try:
                with remote.connection() as conn:
                    conn.request('GET',path,headers={'Cookie':remote.session,'Connection':'close'})
                    response=conn.getresponse()
                    if response.status!=200:
                        remote.result(response)
                    post((time.monotonic(),{'kind':'ready','move':response.getheader('X-MC-Viewport')=='1'}))
                    while not stop.is_set():
                        raw=response.readline(1024*1024)
                        if not raw:raise OSError('连接已结束')
                        post((time.monotonic(),json.loads(raw)))
            except Exception as exc:post((time.monotonic(),{'error':str(exc)}))
        threading.Thread(target=read,daemon=True).start()

    def screen(self,x,z):
        return ((x-self.center[0])*self.scale+self.canvas.winfo_width()/2,
                (z-self.center[1])*self.scale+self.canvas.winfo_height()/2)

    def remove_tile(self,key):
        prev=self.tiles.pop(key,None)
        if prev:self.canvas.delete(prev[2])

    def paint(self,key):
        if self.visible_bounds is None or key not in self.visible_bounds:return
        raw=self.live_pixels.get(key) or self.saved.get(key,('',None,0))[1]
        prev=self.tiles.get(key)
        if prev and raw==prev[0]:return
        self.tile(key,raw)

    def tile(self,key,raw):
        prev=self.tiles.pop(key,None)
        if prev:self.canvas.delete(prev[2])
        if not raw:return
        image=tk.PhotoImage(data=b'P6\n16 16\n255\n'+raw,format='PPM').zoom(self.scale)
        item=self.canvas.create_image(*self.screen(key[0]*16,key[1]*16),image=image,anchor='nw',tags='terrain')
        self.canvas.tag_lower(item)
        self.tiles[key]=(raw,image,item)

    def redraw(self,rebuild=False):
        for key,(raw,image,item) in list(self.tiles.items()):
            if rebuild:self.tile(key,raw)
            else:self.canvas.coords(item,*self.screen(key[0]*16,key[1]*16))
        self.draw_players(time.monotonic())

    def players(self,when,data):
        changed=data['dim']!=self.dim
        center=(16*data['cx']+8,16*data['cz']+8)
        if changed:
            if self.follow.get()=='自由浏览' and data['dim']!=self.dimension.get():return
            self.switch_dimension(data['dim'])
            self.layout_changed()
        if self.anchor is None and self.follow.get()!='自由浏览' and center!=self.center:
            self.center=center
            self.layout_changed()
        live_center=(data['cx'],data['cz'])
        if live_center!=getattr(self,'live_center',None) or changed:
            self.live_center=live_center
            # Keep recent terrain while the saved layer catches up after a pan.
        names=tuple(sorted(row[0] for row in data['players']))
        if names!=self.available:
            self.available=names
            self.people.configure(values=['出生点','自由浏览',*names])
        dims=tuple(sorted(data['dimensions']))
        if tuple(self.dims.cget('values'))!=dims:self.dims.configure(values=dims)
        points={}
        for name,x,z,dim in data['players']:
            if dim!=self.dim:continue
            last=self.motion.get(name)
            if last and math.hypot(x-last[2],z-last[3])<12 and 0<when-last[4]<.3:
                points[name]=(last[2],last[3],x,z,when,min(.15,max(.02,when-last[4])))
            else:points[name]=(x,z,x,z,when,.05)
        self.motion=points
        for name in self.markers.keys()-points.keys():
            for item in self.markers.pop(name):self.canvas.delete(item)
        self.last_frame=when
        if when-self.last_note>.45 or changed:
            self.note.set(f'{self.dim}   X {self.center[0]:.0f}   Z {self.center[1]:.0f}   ·   此维度 {len(points)} 人   ·   '+('存档层暂不可用，请核对 Ubuntu 代理' if self.disk_error else '实时玩家与存档地形，拖动浏览'))
            self.last_note=when

    def draw_players(self,now):
        for name,(px,pz,x,z,when,duration) in self.motion.items():
            t=max(0,min(1,(now-when)/duration))
            sx,sy=self.screen(px+(x-px)*t,pz+(z-pz)*t)
            if name not in self.markers:
                self.markers[name]=(self.canvas.create_oval(0,0,0,0,fill='#ffd477',outline='#18251e',width=2),
                                    self.canvas.create_text(0,0,text=name,fill='white',anchor='s',font=('Segoe UI',10,'bold')))
            dot,label=self.markers[name]
            self.canvas.coords(dot,sx-5,sy-5,sx+5,sy+5)
            self.canvas.coords(label,sx,sy-6)

    def frame_tick(self):
        if not self.active:return
        now=time.monotonic()
        session=(self.app.state.get('startedAt'),self.app.state.get('pid'))
        if session!=self.world_session:
            self.world_session=session
            self.restart()
        self.disk(now)
        if self.stream:
            inbox=self.stream[1]
            for _ in range(32):
                try:when,data=inbox.get_nowait()
                except queue.Empty:break
                if 'error' in data:
                    self.stop_stream()
                    self.note.set('实时地图中断 · '+data['error'])
                    self.motion.clear()
                    for pair in self.markers.values():
                        for item in pair:self.canvas.delete(item)
                    self.markers.clear()
                    self.retry=now+4
                    break
                if data['kind']=='ready':
                    self.can_move=data['move']
                    self.schedule_move()
                elif data['kind']=='players':self.players(when,data)
                elif data['dim']==self.dim:
                    key=(data['x'],data['z'])
                    if data['rgb']:
                        self.live_pixels[key]=base64.b64decode(data['rgb'])
                        self.live_pixels.move_to_end(key)
                        if len(self.live_pixels)>512:
                            evicted,_=self.live_pixels.popitem(last=False)
                            self.paint(evicted)
                    else:self.live_pixels.pop(key,None)
                    self.paint(key)
            if self.last_frame and now-self.last_frame>1.5 and self.stream:
                self.note.set('等待新的服务端位置 · 当前显示最后一次采样')
        elif now>=self.retry and self.app.remote and self.app.server and self.app.state.get('phase')=='running':
            self.connect()
        self.draw_players(now)
        self.deadline+=.010
        remaining=self.deadline-time.monotonic()
        if remaining<=0:
            self.deadline=time.monotonic()+.010
            remaining=.010
        self.timer=self.app.root.after(max(1,round(remaining*1000)),self.frame_tick)
