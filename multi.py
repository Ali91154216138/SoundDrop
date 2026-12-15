"""Sample-aligned parallel encoding of a single continuous PCM decode."""
import contextlib, os, subprocess as sp, threading, math, queue, time
from pathlib import Path

HIDE=getattr(sp,'CREATE_NO_WINDOW',0)
FRAME=1152
GUARD=16
def need(ok):
    if not ok:
        raise ValueError("Incomplete audio block")
def _tag_crc(b):
    c=0
    for v in b:
        c^=v
        for i in range(8):c=(c>>1)^(0xa001 if c&1 else 0)
    return c.to_bytes(2,'big')
def spawn(cmd,cwd,opts):
    # Windows' default anonymous pipe is small compared to PCM buffers.
    # Wider pipes cut context switches without keeping an entire track in RAM.
    kwargs=dict(cwd=cwd,creationflags=HIDE,stderr=sp.DEVNULL)
    if os.name!='nt':
        return sp.Popen(cmd,**kwargs,**opts)
    import _winapi,msvcrt
    def pair():
        rd,wr=_winapi.CreatePipe(None,512*1024)
        return (os.fdopen(msvcrt.open_osfhandle(rd,os.O_RDONLY|os.O_BINARY),'rb'),
                os.fdopen(msvcrt.open_osfhandle(wr,os.O_WRONLY|os.O_BINARY),'wb'))
    with contextlib.ExitStack() as child,contextlib.ExitStack() as parent:
        args=dict(opts)
        streams={}
        for key in ('stdin','stdout'):
            if args.get(key)!=sp.PIPE:continue
            r,w=pair()
            a,b=(r,w) if key=='stdin' else (w,r)
            args[key]=child.enter_context(a)
            streams[key]=parent.enter_context(b)
        p=sp.Popen(cmd,**kwargs,**args)
        for key,f in streams.items():setattr(p,key,f)
        parent.pop_all()
        return p
def choose(seconds):
    cores=(getattr(os,'process_cpu_count',os.cpu_count)() or 1)
    if seconds<85 or cores<3:return 0
    return min(7,max(2,cores-1),max(2,int(seconds//32)))

class Parallel:
    def __init__(self,job,seconds,callback,n=None):
        self.job=job
        self.rate,self.channels,self.bitrate=(32000,1,96) if job.speech else (48000,2,192)
        self.framebytes=144000*self.bitrate//self.rate
        self.mark=21 if job.speech else 36
        self.pcm=FRAME*2*self.channels
        self.n=n or choose(seconds)
        self.block=max(160,min(1200,math.ceil(seconds*self.rate/self.n/FRAME/2)))
        self.callback=callback
        self.workers=[]
        self.routes=[]
        self.aborted=threading.Event()
        self.total=0
        self.started=time.monotonic()
        self.timing={}
    def start(self,cmd,**opts):
        j=self.job
        with j.s.lock:
            j.check()
            need(not self.aborted.is_set())
            p=spawn([j.s.ff,'-v','error','-nostdin','-y',*cmd],j.folder,opts)
            j.children.add(p)
            return p
    def release(self,p):
        if p.poll() is None:
            with contextlib.suppress(OSError):p.kill()
        with contextlib.suppress(OSError):p.wait()
        with self.job.s.lock:
            self.job.children.discard(p)
        for f in (p.stdin,p.stdout):
            if f:
                with contextlib.suppress(OSError,ValueError):f.close()
    def feed(self,w):
        try:
            while not self.aborted.is_set():
                try:item=w['queue'].get(timeout=.12)
                except queue.Empty:continue
                if item is None:break
                for block in item:
                    if block:w['proc'].stdin.write(block)
            w['proc'].stdin.close()
        except (OSError,ValueError):
            self.aborted.set()
    def worker(self):
        path=self.job.folder/('lane'+str(len(self.workers))+'.mp3')
        args=['-f','s16le','-ar',str(self.rate),'-ac',str(self.channels),'-i','pipe:0',
            '-c:a','libmp3lame','-compression_level','5','-reservoir','0','-b:a',str(self.bitrate)+'k',
            '-id3v2_version','0','-write_xing','1',str(path)]
        p=self.start(args,stdin=sp.PIPE,stdout=sp.DEVNULL)
        w={'proc':p,'queue':queue.Queue(maxsize=1),'path':path,'offset':0}
        w['thread']=threading.Thread(target=self.feed,args=(w,),daemon=True)
        self.workers.append(w)
        w['thread'].start()
        return w
    def send(self,w,blocks):
        while True:
            self.job.check()
            need(not self.aborted.is_set())
            try:
                w['queue'].put(blocks,timeout=.08)
                return
            except queue.Full:pass
    def distribute(self,decode):
        block=self.block*self.pcm
        guard=GUARD*self.pcm
        prev=tail=b''
        while True:
            self.job.check()
            data=tail+decode.stdout.read(block+guard-len(tail))
            if not data:break
            # EOF must not fall inside the overlap of two lanes.
            last=len(data)<block+guard
            take=len(data) if last else block
            idx=len(self.routes)%self.n
            w=self.worker() if idx>=len(self.workers) else self.workers[idx]
            self.send(w,(prev,data))
            start=w['offset']+len(prev)//self.pcm
            self.routes.append((idx,start,take//self.pcm))
            w['offset']+=(len(prev)+len(data))//self.pcm
            self.total+=take
            self.callback(self.total/(2*self.channels*self.rate))
            if last:break
            prev=data[block-guard:block]
            tail=data[block:]
        need(self.routes and not self.total%(2*self.channels))
        for w in self.workers:self.send(w,None)
        self.timing['decode']=round(time.monotonic()-self.started,3)
        need(decode.wait()==0)
        for w in self.workers:
            w['thread'].join()
            need(w['proc'].wait()==0)
        need(not self.aborted.is_set())
        self.timing['encode']=round(time.monotonic()-self.started,3)
    def info(self,f):
        x=self.mark
        f.seek(0)
        h=f.read(self.framebytes)
        need(h[:2]==b'\xff\xfb' and h[x:x+4] in (b'Info',b'Xing') and h[x+7]==15)
        count=int.from_bytes(h[x+8:x+12],'big')
        need((count+1)*self.framebytes==f.seek(0,2))
        return count,h[x+141:x+144]
    def mux(self,out):
        # Use the native MP3 muxer for an index, ID3 title and music CRC.
        # Only the very first delay and the very last padding apply.
        args=['-f','mp3','-i','pipe:0','-c:a','copy','-map_metadata','-1',
              '-metadata','title='+self.job.info['title'],'-id3v2_version','3','-write_xing','1',str(out)]
        p=self.start(args,stdin=sp.PIPE,stdout=sp.DEVNULL)
        try:
            count=0
            with contextlib.ExitStack() as ctx:
                inputs=[ctx.enter_context(w['path'].open('rb')) for w in self.workers]
                stats=[self.info(f) for f in inputs]
                for i,(idx,offset,size) in enumerate(self.routes):
                    self.job.check()
                    f=inputs[idx]
                    available,tail=stats[idx]
                    if i==len(self.routes)-1:size=available-offset
                    need(size>0 and offset+size<=available)
                    f.seek((offset+1)*self.framebytes)
                    data=f.read(size*self.framebytes)
                    need(len(data)==size*self.framebytes and data[:2]==b'\xff\xfb' and data[4]==0 and data[5]<128)
                    p.stdin.write(data)
                    count+=size
            p.stdin.close()
            need(p.wait()==0)
            tag=int.from_bytes(tail,'big')
            samples=count*FRAME-(tag>>12)-(tag&4095)
            need(0<=samples-self.total//(2*self.channels)<=47)
            with out.open('r+b') as f:
                id3=f.read(10)
                need(id3[:3]==b'ID3')
                offset=10+sum(id3[9-i]<<(i*7) for i in range(4))
                f.seek(offset)
                h=bytearray(f.read(self.framebytes))
                x=self.mark
                need(h[x:x+4] in (b'Info',b'Xing') and h[x+7]==15 and count==int.from_bytes(h[x+8:x+12],'big'))
                need(f.seek(0,2)-offset==(1+count)*self.framebytes)
                h[x+141:x+144]=tail
                h[x+154:x+156]=b'\0\0'
                h[x+154:x+156]=_tag_crc(h[:190])
                f.seek(offset)
                f.write(h)
            self.timing['mux']=round(time.monotonic()-self.started,3)
        finally:self.release(p)
    def run(self,source_args,out,feed=None):
        cmd=['-xerror',*source_args,'-map','0:a:0','-vn','-sn','-dn','-map_metadata','-1',
             '-f','s16le','-ar',str(self.rate),'-ac',str(self.channels),'-flush_packets','0','pipe:1']
        p=self.start(cmd,stdin=sp.PIPE if feed else sp.DEVNULL,stdout=sp.PIPE)
        receiver=None
        complete=[]
        try:
            if feed:
                def send():
                    try:complete.append(feed(p.stdin))
                    except (OSError,ValueError,RuntimeError):pass
                    finally:
                        with contextlib.suppress(ValueError,OSError):p.stdin.close()
                receiver=threading.Thread(target=send,daemon=True)
                receiver.start()
            self.distribute(p)
            if feed:
                receiver.join()
                need(complete==[True])
            self.mux(out)
            return self.total/(self.channels*2*self.rate)
        finally:
            self.aborted.set()
            if p.poll() is None:
                with contextlib.suppress(OSError):p.kill()
            if receiver:receiver.join(timeout=1)
            self.release(p)
            for w in self.workers:
                self.release(w['proc'])
                w['thread'].join(timeout=.5)
                with contextlib.suppress(OSError):w['path'].unlink()

