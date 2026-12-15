"""SoundDrop • local HTML audio converter. Python 3.11+."""
import contextlib, hashlib, json, math, os, re, secrets, shutil, subprocess, sys, tempfile
import threading, time, unicodedata, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote, quote

VERSION = '2026.12.12'
SHA = '64dc23fcd1838b1c085d20b4e60c63add7d8847f93348f58f28dc91ddf9a07cf'
FORMATS = {'mp3':'audio/mpeg','m4a':'audio/mp4','wav':'audio/wav'}
MAX_INPUT = 24*1024**3
HIDDEN=getattr(subprocess,'CREATE_NO_WINDOW',0)
MP3_FLAGS=['-c:a','libmp3lame','-compression_level','5','-b:a','192k','-ar','44100','-ac','2']
SPEECH_FLAGS=['-c:a','libmp3lame','-compression_level','5','-b:a','96k','-ar','32000','-ac','1']
STANDBY="""
import sys, json, os
sys.path.insert(0,sys.argv[1])
import yt_dlp
from yt_dlp.extractor.youtube import YoutubeIE
yt_dlp.plugin_dirs.value=[]
yt_dlp.IN_CLI.value=True
from yt_dlp.utils import get_windows_version
get_windows_version()
print('SD_READY',flush=True)
line=sys.stdin.buffer.readline()
if line:
    folder,options=json.loads(line)
    os.chdir(folder)
    sys.argv=[sys.argv[1],*options]
    parser, opts, urls, params=yt_dlp.parse_options(options)
    parser.destroy()
    with yt_dlp.YoutubeDL(params,auto_init=False) as ydl:
        ydl.add_info_extractor(YoutubeIE())
        # Keep the downloader's native DASH handling. Smaller initial pieces
        # allow medium-length clips to start encoding before EOF.
        from yt_dlp.utils import update_url_query
        selector=ydl.format_selector
        def split_audio(ctx):
            for f in selector(ctx):
                n=f.get('filesize')
                if (f.get('protocol')=='http_dash_segments' and f.get('vcodec')=='none'
                        and isinstance(n,int) and 1572864<=n<=1024**3 and f.get('fragments')
                        and f.get('url') and params.get('concurrent_fragment_downloads',1)>1):
                    def piece(a,b):
                        return update_url_query(f['url'],{'range':str(a)+'-'+str(b)})
                    first=f['fragments'][0].get('url')
                    if first in (piece(0,min(10485759,n)),piece(0,min(10485759,n-1))):
                        size=min(10485760,max(512*1024,(n+7)//8))
                        start=min(768*1024,size)
                        parts=[{'url':piece(0,start-1)}]
                        parts.extend({'url':piece(a,min(n-1,a+size-1))} for a in range(start,n,size))
                        f={**f,'fragments':parts}
                yield f
        if callable(selector):ydl.format_selector=split_audio
        try:
            result=ydl.download_with_info_file(opts.load_info_filename) if opts.load_info_filename else ydl.download(urls)
        except yt_dlp.DownloadError:
            raise SystemExit(1)
        raise SystemExit(result)
"""
def python_bin():
    python=Path(sys.executable)
    if python.name.lower()=='pythonw.exe' and python.with_name('python.exe').is_file():
        python=python.with_name('python.exe')
    return str(python)
FF_INPUT = ['-protocol_whitelist','file','-format_whitelist',
 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mpegts,avi,asf,mpeg,mpegvideo,flv,ogg,mp3,aac,wav,flac,aiff,ac3,eac3,amr,caf,opus']
from multi import Parallel, choose
class Problem(Exception): pass
class Stopped(Exception): pass

def video_id(raw):
    raw=raw.strip()
    if not raw or len(raw)>4096 or re.search(r'[\x00-\x20\\]',raw): return ''
    try:
        url=urlsplit(raw if '://' in raw else 'https://'+raw)
        if url.scheme not in ('http','https') or url.username is not None or url.port is not None: return ''
        path=url.path.strip('/').split('/')
        if url.hostname in ('youtu.be','www.youtu.be') and len(path)==1: v=path[0]
        elif url.hostname in ('www.youtube.com','youtube.com','m.youtube.com','music.youtube.com','youtube-nocookie.com','www.youtube-nocookie.com'):
            if path==['watch']: v=parse_qs(url.query).get('v',[''])[0]
            elif len(path)==2 and path[0] in ('shorts','live','embed','v'): v=path[1]
            else: return ''
        else: return ''
        return v if re.fullmatch('[A-Za-z0-9_-]{11}',v) else ''
    except ValueError: return ''

def clean(s):
    s=unicodedata.normalize('NFC',str(s))
    s=''.join(c for c in s if not unicodedata.category(c).startswith('C'))
    s=re.sub(r'[<>:"/\\|?*]+',' ',s)
    s=' '.join(s.split())[:105].strip(' .') or 'SoundDrop'
    return '_'+s if re.match(r'(?i)^(CON|AUX|NUL|PRN|COM[0-9]|LPT[0-9])(\.|$)',s) else s

def tool(name):
    for loc in os.environ.get('PATH','').split(os.pathsep):
        folder=Path(loc.strip(' "'))
        if not folder.is_absolute() or str(folder).startswith('\\\\'): continue
        path=folder/(name+('.exe' if os.name=='nt' else ''))
        if path.is_file():
            if name in ('ffmpeg','ffprobe') and folder.name.lower()=='bin' and folder.parent.name.lower()=='chocolatey':
                native=folder.parent/'lib'/'ffmpeg'/'tools'/'ffmpeg'/'bin'/path.name
                if native.is_file():return str(native)
            return str(path)
    return None

def duration(meta):
    try:
        n=float(meta)
        return n if math.isfinite(n) and n>0 else 0
    except (ValueError,TypeError):return 0

def ytflags(node,fmt,cache=None,parallel=True,speech=False):
    selector='ba[ext=m4a]/ba/b' if fmt=='m4a' else 'ba/b'
    if fmt=='mp3':
        selector='ba[abr>=45][abr<=80]/ba[abr<=96]/ba/b' if speech else 'ba[abr>=100]/ba/b'
    return ['--ignore-config','--no-plugin-dirs',*(['--cache-dir',str(cache)] if cache else ['--no-cache-dir']),'--no-remote-components',
        '--no-part',
        *(['--concurrent-fragments','4','--extractor-args','youtube:formats=dashy;player_skip=initial_data'] if parallel else []),
        '--no-playlist','--no-js-runtimes','--js-runtimes','node:'+node,
        '--no-simulate','--match-filters','!is_live & live_status!=is_upcoming',
        '--no-warnings','--newline','--progress','--no-colors','--encoding','utf-8',
        '--progress-template','download:SD_PCT%(progress._percent_str)s SD_RATE%(progress.speed)s',
        '--print','before_dl:SD_META%(.{title,duration,available_at,filesize,acodec,vcodec,protocol,ext})j','--abort-on-unavailable-fragments',
        '--socket-timeout','20','--retries','2','--fragment-retries','2','--extractor-retries','1',
        '--fixup','never','-f',selector,
        '-o','source.%(ext)s']

def readable_error(t):
    t=t.lower()
    if 'private video' in t or 'sign in' in t or 'age-restricted' in t or 'members-only' in t:
        return 'YouTube requires a sign-in or verification. You can use a video file you already have.'
    if 'not available' in t or 'video unavailable' in t or 'blocked' in t or '403' in t:
        return 'YouTube did not make an audio stream available. Try a different link or use a video file.'
    if any(s in t for s in ('timed out','connection','network','getaddrinfo','resolve','proxy','certificate')):
        return 'Could not reach YouTube. Check your connection, or use a file saved on this device.'
    if 'no space' in t:return 'Your temporary drive ran out of space. Free up some space and retry.'
    return 'Could not retrieve this video. Use a public, completed video or choose a saved file.'

class StreamMP3:
    """Read committed bytes as they arrive. Keep the verified input for a seekable retry."""
    def __init__(self,job,path):
        self.job,self.path=job,path
        self.finished=threading.Event()
        self.result=job.folder/'converting.mp3'
        self.tried_parallel=False
        self.ok=False
        self.thread=threading.Thread(target=self.encode,daemon=True)
        self.thread.start()
    def finish(self):
        self.finished.set()
        self.thread.join()
        return self.ok
    def encode(self):
        j=self.job
        proc=None
        receiver=None
        try:
            while not self.finished.is_set() and not j.cancelled.is_set():
                if self.path.exists() and self.path.stat().st_size>=32768:break
                self.finished.wait(.045)
            if j.cancelled.is_set() or not self.path.exists():return
            with self.path.open('rb',buffering=0) as f:
                head=f.read(32768)
                # An MP4 with its sample table at the end must be read by filename.
                if not head:return
                if head[4:8]==b'ftyp':
                    moov,mdat=head.find(b'moov'),head.find(b'mdat')
                    if moov<0 or 0<=mdat<moov:return
                flags=['-protocol_whitelist','pipe',*FF_INPUT[2:]]
                seconds=j.info.get('duration',0)
                if choose(seconds):
                    def feed(writer):
                        writer.write(head)
                        while not (j.cancelled.is_set() or encoder.aborted.is_set()):
                            done=self.finished.is_set()
                            chunk=f.read(256*1024)
                            if chunk:writer.write(chunk)
                            elif done:return f.tell()==self.path.stat().st_size
                            else:self.finished.wait(.025)
                        return False
                    def progress(t):
                        with j.s.lock:
                            j.check()
                            j.encoded=t
                            j.transfer_progress()
                    encoder=Parallel(j,seconds,progress)
                    self.tried_parallel=True
                    encoder.run([*flags,'-i','pipe:0'],self.result,feed)
                    self.ok=True
                    return
                args=[j.s.ff,'-nostdin','-v','error','-xerror','-y',*flags,'-i','pipe:0',
                      '-map','0:a:0','-vn','-sn','-dn','-map_metadata','-1','-map_chapters','-1',
                      '-metadata','title='+j.info['title'],*j.mp3_flags,'-progress','pipe:1','-nostats',str(self.result)]
                with j.s.lock:
                    j.check()
                    proc=j.encoder=subprocess.Popen(args,cwd=j.folder,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,creationflags=HIDDEN)
                def receive():
                    for line in proc.stdout:
                        if line.startswith(b'out_time_us='):
                            t=duration(line[12:].strip())/1e6
                            with j.s.lock:
                                if j.cancelled.is_set():return
                                j.encoded=t
                                j.transfer_progress()
                receiver=threading.Thread(target=receive,daemon=True)
                receiver.start()
                proc.stdin.write(head)
                while True:
                    j.check()
                    done=self.finished.is_set()
                    chunk=f.read(256*1024)
                    if chunk:
                        proc.stdin.write(chunk)
                    elif done:break
                    else:self.finished.wait(.035)
                proc.stdin.close()
                self.ok=proc.wait()==0 and self.result.exists() and self.result.stat().st_size>0 and f.tell()==self.path.stat().st_size
        except (OSError,ValueError,Stopped):pass
        finally:
            if proc:
                if proc.poll() is None:
                    with contextlib.suppress(OSError):proc.kill()
                proc.wait()
                if receiver:receiver.join()
                with contextlib.suppress(OSError):proc.stdin.close()
                proc.stdout.close()
                with j.s.lock:j.encoder=None

class Job:
    def __init__(self,server,fmt,title,speech=False):
        self.speech=speech
        self.mp3_flags=SPEECH_FLAGS if speech else MP3_FLAGS
        self.s=server
        self.ident=secrets.token_hex(12)
        self.folder=server.root/self.ident
        self.folder.mkdir()
        self.fmt=fmt
        self.file=self.folder/('track.'+fmt)
        self.info={'id':self.ident,'title':clean(title),'format':fmt,'state':'busy','progress':0,'stage':'Getting ready'}
        self.cancelled=threading.Event()
        self.process=None
        self.encoder=None
        self.children=set()
        self.streaming=None
        self.transfer=0.
        self.encoded=0.
        self.video=''
        self.meta={}
        self.touched=time.monotonic()
    def check(self):
        if self.cancelled.is_set():raise Stopped
    def change(self,**kw):
        with self.s.lock:
            self.check()
            self.info.update(kw)
            self.touched=time.monotonic()
    def cancel(self):
        with self.s.lock:
            if self.info['state']!='busy':return
            self.cancelled.set()
            self.info.update(state='cancelled',stage='Cancelled')
            for proc in (self.process,self.encoder,*self.children):
                if proc and proc.poll() is None:
                    with contextlib.suppress(OSError):proc.kill()
    def transfer_progress(self):
        seconds=self.info.get('duration',0)
        if self.streaming:
            encoded=min(1,self.encoded/seconds) if seconds else 0
            value=.08+.51*self.transfer+.37*encoded
            stage='Downloading and encoding in parallel' if self.children else ('Getting audio and encoding MP3' if self.encoder else 'Getting audio')
            if self.transfer>=1:stage='Encoding MP3 in parallel' if self.children and encoded<.98 else 'Finishing MP3'
        else:
            value=.08+.55*self.transfer
            stage='Getting audio'
        self.change(progress=max(value,self.info.get('progress',0)),stage=stage)
    def run(self,args,cb=None):
        with self.s.lock:
            self.check()
            proc=None
            custom=len(args)>3 and args[2]==str(self.s.engine) and '--concurrent-fragments' in args
            if custom and self.s.standby is None:self.s.preheat(force=True)
            if custom and self.s.standby is not None:
                worker,self.s.standby=self.s.standby,None
                try:
                    if worker.poll() is None:
                        worker.stdin.write(json.dumps([str(self.folder),args[3:]])+'\n')
                        worker.stdin.close()
                        proc=worker
                except OSError:pass
                if proc is None:self.s.close_worker(worker)
            proc=self.process=proc or subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                cwd=self.folder,stdin=subprocess.DEVNULL,text=True,encoding='utf-8',errors='replace',
                creationflags=HIDDEN)
        out=''
        try:
            for line in proc.stdout:
                self.check()
                out=(out+line)[-16384:]
                if cb:cb(line.strip())
            code=proc.wait()
            self.check()
            return code,out
        finally:
            if proc.poll() is None:proc.kill()
            proc.wait()
            proc.stdout.close()
            with self.s.lock:self.process=None
    def fetch(self,vid):
        node=self.s.node
        if not self.s.engine:raise Problem('For YouTube links install yt-dlp on PATH and restart SoundDrop.')
        if not node:raise Problem('The Windows app needs Node.js 22 or newer to read YouTube links.')
        self.change(stage='Reading YouTube video',progress=.035)
        def report(line):
            if line.startswith('SD_META'):
                with contextlib.suppress(ValueError,AttributeError):
                    m=self.meta=json.loads(line[7:])
                    stage='Waiting for YouTube' if duration(m.get('available_at'))>time.time() else 'Getting audio'
                    self.change(title=clean(m.get('title') or self.info['title']),duration=duration(m.get('duration')),stage=stage,progress=.08)
                    ext=m.get('ext')
                    if self.fmt=='mp3' and ext in ('m4a','webm','opus','ogg','mp4') and m.get('vcodec')=='none' and not self.streaming:
                        self.streaming=StreamMP3(self,self.folder/('source.'+ext))
            elif line.startswith('SD_PCT'):
                m=re.search(r'([\d.]+)%',line)
                if m:
                    with self.s.lock:
                        self.transfer=max(self.transfer,min(1,float(m[1])/100))
                        self.info['speed']=duration(line.partition('SD_RATE')[2]) if self.transfer<1 else 0
                        self.transfer_progress()
        for parallel in (True,False):
            self.check()
            options=ytflags(node,self.fmt,self.s.root/'player-cache',parallel,self.speech)
            if self.s.ff:options.extend(['--ffmpeg-location',str(Path(self.s.ff).parent)])
            runtime=[str(self.s.engine)] if Path(self.s.engine).suffix.lower()=='.exe' else [python_bin(),'-I',str(self.s.engine)]
            cmd=runtime+options+['--','https://www.youtube.com/watch?v='+vid]
            code,log=self.run(cmd,report)
            files=[f for f in self.folder.glob('source.*') if re.fullmatch(r'source\.[a-zA-Z0-9]{1,10}',f.name) and f.suffix not in ['.part','.ytdl']]
            expected=duration(self.meta.get('filesize'))
            bad_size=bool(len(files)==1 and expected and files[0].stat().st_size!=expected and self.meta.get('protocol') in ('http_dash_segments','https','http'))
            if not code and not bad_size:
                if len(files)!=1:raise Problem('Select one finished video. Live streams and scheduled premieres are unavailable.')
                self.transfer=1
                self.change(speed=0)
                if self.streaming:self.streaming.finished.set()
                return files[0]
            retry=bad_size or any(w in log.lower() for w in ('fragment','requested format is not available','http error 416','no video formats found','traceback (most recent call last)'))
            if not parallel or not retry or '429' in log or 'sign in' in log.lower():
                if bad_size:raise Problem('The source stream was incomplete. Please retry the download.')
                raise Problem(readable_error(log))
            if self.streaming:self.streaming.finish()
            self.streaming=None
            self.meta={}
            self.transfer=self.encoded=0.
            for f in self.folder.glob('source.*'):
                with contextlib.suppress(OSError):f.unlink()
            self.change(stage='Retrying with the standard download',progress=.045)
    def probe(self,path):
        code,st=self.run([self.s.probe,'-v','error',*FF_INPUT,'-show_entries','stream=codec_type,codec_name,duration:format=duration,format_name','-of','json',str(path)])
        if code:raise Problem('This media could not be read. Choose a complete MP4, MOV, WebM or audio file.')
        obj=json.loads(st)
        streams=obj.get('streams') or []
        stream=next((s for s in streams if s.get('codec_type')=='audio'),None)
        if not stream:raise Problem('This video has no audio track. Try a video with sound.')
        self.only_audio=len(streams)==1
        self.container=obj.get('format',{}).get('format_name','').split(',')
        return stream.get('codec_name'),duration(stream.get('duration')) or duration(obj.get('format',{}).get('duration'))
    def ready(self,total):
        if not total or not self.file.is_file() or not self.file.stat().st_size:raise Problem('Could not verify the full export. Try another format.')
        self.change(state='done',progress=1,stage='Audio ready',size=self.file.stat().st_size,duration=total)
    def execute(self,vid=''):
        path=None
        try:
            if not (self.s.ff and self.s.probe):raise Problem('Install FFmpeg and FFprobe on PATH and restart SoundDrop.')
            self.video=vid
            path=self.s.reuse(self,vid) if vid else self.folder/'input.media'
            cached=bool(vid and path)
            if not path:path=self.fetch(vid)
            begin=.64 if vid and not cached else .24
            self.change(stage='Checking audio',progress=max(begin,self.info['progress']))
            codec,seconds=self.probe(path)
            source_duration=self.info.get('duration',0)
            if source_duration and seconds and seconds+max(3,source_duration*.01)<source_duration:
                raise Problem('The source stream was incomplete. Please retry the download.')
            if vid and self.only_audio and seconds and not cached:
                self.s.remember(self,path)
            if vid and self.only_audio and self.fmt=='m4a' and codec=='aac' and path.suffix=='.m4a' and seconds and 'm4a' in self.container:
                with path.open('rb') as src:head=src.read(4096)
                if head[4:8]==b'ftyp' and b'moof' not in head and self.meta.get('protocol') not in ('m3u8','m3u8_native'):
                    path.replace(self.file)
                    self.ready(seconds)
                    return
            tried_parallel=bool(self.streaming and self.streaming.tried_parallel)
            if self.streaming:
                self.change(stage='Finishing MP3',duration=seconds)
                if self.streaming.finish() and seconds:
                    self.check()
                    try:
                        outcodec,total=self.probe(self.streaming.result)
                        if outcodec=='mp3' and self.only_audio and abs(total-seconds)<max(.3,seconds*.0001):
                            self.streaming.result.replace(self.file)
                            self.ready(total)
                            return
                    except Problem:pass
                self.streaming=None
                self.check()
            if self.fmt=='mp3' and codec!='mp3' and choose(seconds) and not tried_parallel:
                self.change(stage='Encoding MP3 in parallel',duration=seconds)
                def report_parallel(t):
                    self.change(progress=begin+(.90-begin)*min(1,t/seconds))
                try:
                    encoder=Parallel(self,seconds,report_parallel)
                    samples_time=encoder.run([*FF_INPUT,'-i',str(path)],self.file)
                    self.check()
                    self.change(stage='Verifying MP3',progress=.97)
                    finalcodec,total=self.probe(self.file)
                    if finalcodec=='mp3' and self.only_audio and abs(total-samples_time)<.15 and abs(total-seconds)<max(.35,seconds*.0001):
                        self.ready(total)
                        return
                except (ValueError,OSError,Problem):pass
                self.check()
            if self.fmt=='wav' and seconds*192000>shutil.disk_usage(self.folder).free-1024**2*10:
                raise Problem('There is not enough room for a WAV this long. Try M4A or MP3.')
            self.change(duration=seconds,stage='Exporting '+self.fmt.upper())
            def report(line):
                if line.startswith('out_time_us=') and seconds:
                    t=duration(line.split('=',1)[1])/1e6
                    self.change(progress=begin+(.975-begin)*min(1,t/seconds))
            base=[self.s.ff,'-nostdin','-y','-hide_banner','-loglevel','error',*FF_INPUT,'-i',str(path),'-map','0:a:0','-vn','-sn','-dn','-map_metadata','-1','-map_chapters','-1','-metadata','title='+self.info['title']]
            modes={'mp3':self.mp3_flags,
                   'm4a':['-c:a','aac','-b:a','192k','-ar','48000','-ac','2','-movflags','+faststart'],
                   'wav':['-c:a','pcm_s16le','-ar','48000','-ac','2','-rf64','auto']}
            def encode(flags):
                return self.run(base+flags+['-progress','pipe:1','-nostats',str(self.file)],report)
            copy_audio=not self.speech and (self.fmt,codec) in (('m4a','aac'),('mp3','mp3'))
            if copy_audio:
                self.change(stage='Copying original audio')
                code,out=encode(['-c:a','copy'])
            if not copy_audio or code:
                code,out=encode(modes[self.fmt])
            if code or not self.file.is_file():
                if 'no space' in out.lower():raise Problem('There is not enough free disk space for your audio file.')
                raise Problem('The audio track could not be exported. Try another format or a different file.')
            _,total=self.probe(self.file)
            if not total or seconds and total+max(.65,seconds*.001)<seconds:
                raise Problem('The export failed the duration check. Try a different format.')
            self.ready(total)
        except Stopped:pass
        except Exception as ex:
            with contextlib.suppress(Stopped):
                self.change(state='failed',stage=str(ex) if isinstance(ex,Problem) else 'Could not finish the export. Check your file, free space and audio tools.')
        finally:
            if self.streaming:
                if self.info['state']!='done':
                    with self.s.lock:
                        for proc in (self.encoder,*self.children):
                            if proc and proc.poll() is None:
                                with contextlib.suppress(OSError):proc.kill()
                self.streaming.finish()
            for f in self.folder.glob('*'):
                if f!=self.file or self.info['state']!='done':
                    with contextlib.suppress(OSError):f.unlink()

class Endpoint(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def setup(self):
        super().setup()
        self.connection.settimeout(90)
    def headers_for(self,code,mime,n):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(n))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src 'self' blob:; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    def respond(self,data,code=200):
        raw=json.dumps(data,ensure_ascii=False).encode('utf8')
        self.headers_for(code,'application/json; charset=utf-8',len(raw))
        self.end_headers()
        if self.command!='HEAD': self.wfile.write(raw)
    def route(self):
        s=self.server
        if (self.headers.get('Host')!=s.host or not self.path.startswith(s.base)
            or self.headers.get('Origin','http://'+s.host)!='http://'+s.host
            or self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none')
            or self.command=='POST' and self.headers.get('X-SoundDrop')!='1'):
            self.respond({'error':'Invalid session.'},403)
            return None
        s.last=time.monotonic()
        return urlsplit(self.path).path[len(s.base):]
    def lookup(self,key):
        with self.server.lock:
            job=self.server.jobs.get(key)
            if job:job.touched=time.monotonic()
        if not job:self.respond({'error':'This export has expired. Please try again.'},404)
        return job
    def do_POST(self):
        s=self.server
        action=self.route()
        if action is None:return
        if action=='ping':return self.respond({'ok':1})
        if action.startswith('cancel/'):
            job=self.lookup(action[7:])
            if job:
                job.cancel()
                self.respond({'ok':1})
            return
        if action=='quit':
            s.stop.set()
            return self.respond({'ok':1})
        if action not in ('link','file'):return self.respond({'error':'Unknown command.'},404)
        fmt=self.headers.get('X-Format','')
        if fmt not in FORMATS:return self.respond({'error':'Choose a valid format.'},400)
        try:size=int(self.headers.get('Content-Length','0'))
        except ValueError:size=0
        if not 0<size<=(MAX_INPUT if action=='file' else 16384) or self.headers.get('Transfer-Encoding'):
            return self.respond({'error':'Choose one nonempty file up to 24 GB, or enter one video link.'},400)
        vid=''
        if action=='link':
            vid=video_id(self.rfile.read(size).decode('utf8','replace'))
            if not vid:return self.respond({'error':'Paste a YouTube link to one video, including its video ID.'},400)
            if not (s.engine and s.node):
                return self.respond({'error':'For YouTube links, install yt-dlp and Node.js 22+ on PATH and restart SoundDrop.'},400)
            title='YouTube '+vid
        else:
            title=unquote(self.headers.get('X-Filename','Video')[:1200]).rsplit('.',1)[0]
            if size>shutil.disk_usage(s.root).free-16*1024**2:
                return self.respond({'error':'Not enough free space on the local drive.'},413)
        speech=bool(vid and fmt=='mp3' and self.headers.get('X-Profile')=='speech')
        with s.lock:
            if vid:
                for previous in reversed(s.jobs.values()):
                    if previous.video==vid and previous.fmt==fmt and previous.speech==speech and previous.info['state']=='done' and previous.file.is_file():
                        previous.touched=time.monotonic()
                        return self.respond({'id':previous.ident,'cached':True})
            if any(j.info['state']=='busy' for j in s.jobs.values()):
                return self.respond({'error':'A conversion is already running. Wait for it or cancel it first.'},409)
            job=Job(s,fmt,title,speech)
            s.jobs[job.ident]=job
        if not vid:
            try:
                with (job.folder/'input.media').open('wb') as out:
                    while size:
                        data=self.rfile.read(min(size,1024*1024))
                        if not data:raise IOError()
                        out.write(data)
                        size-=len(data)
            except OSError:
                job.cancel()
                with contextlib.suppress(OSError):(job.folder/'input.media').unlink()
                return self.respond({'error':'Could not read the whole file. Please try again.'},400)
        threading.Thread(target=job.execute,args=(vid,),daemon=True).start()
        self.respond({'id':job.ident})
    def do_HEAD(self):self.do_GET()
    def do_GET(self):
        action=self.route()
        if action is None:return
        if action=='':
            raw=self.server.page
            self.headers_for(200,'text/html; charset=utf-8',len(raw))
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(raw)
            return
        how,_,key=action.partition('/')
        if how not in ('status','play','save'):return self.respond({},404)
        job=self.lookup(key)
        if not job:return
        with self.server.lock:info=job.info.copy()
        if how=='status':return self.respond(info)
        if info['state']!='done':return self.respond({'error':'Audio is not ready.'},409)
        size=info['size']
        start,end=0,size-1
        requested=self.headers.get('Range')
        if requested:
            r=re.fullmatch(r'bytes=(\d*)-(\d*)',requested)
            if not r or not (r[1] or r[2]):return self.respond({},416)
            if r[1]:
                start=int(r[1][:18])
                if r[2]:end=min(end,int(r[2][:18]))
            else:start=max(0,size-int(r[2][:18]))
            if start>end:return self.respond({},416)
        self.headers_for(206 if requested else 200,FORMATS[job.fmt],end-start+1)
        self.send_header('Accept-Ranges','bytes')
        if requested:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        if how=='save':
            self.send_header('Content-Disposition',"attachment; filename=\"SoundDrop."+job.fmt+"\"; filename*=UTF-8''"+quote(info['title']+(' (mono)' if job.speech else '')+'.'+job.fmt,safe=''))
        self.end_headers()
        if self.command=='HEAD':return
        with contextlib.suppress(OSError):
            with job.file.open('rb') as f:
                f.seek(start)
                left=end-start+1
                while left:
                    b=f.read(min(left,256*1024))
                    if not b:break
                    self.wfile.write(b)
                    left-=len(b)
                    job.touched=time.monotonic()

class App(ThreadingHTTPServer):
    def __init__(self,root,page,engine):
        super().__init__(('127.0.0.1',0),Endpoint)
        self.host='127.0.0.1:'+str(self.server_port)
        self.base='/'+secrets.token_hex(24)+'/'
        self.url='http://'+self.host+self.base
        self.page=page
        self.engine=engine
        self.node=tool('node')
        self.ff,self.probe=tool('ffmpeg'),tool('ffprobe')
        self.root=root
        self.stop=threading.Event()
        self.lock=threading.RLock()
        self.jobs={}
        self.last=time.monotonic()
        self.timeout=1
        self.standby=None
        self.warm_after=0
        self.recent=None
    def reuse(self,job,vid):
        with self.lock:
            if not self.recent:return None
            code,path,at,title,meta,small=self.recent
            if small and not job.speech:return None
            if code!=vid or time.monotonic()-at>1800:return None
            target=job.folder/('source'+path.suffix)
            try:shutil.copyfile(path,target)
            except OSError:return None
            job.meta=meta
            job.change(stage='Using saved audio',title=title,duration=duration(meta.get('duration')),progress=.22)
            return target
    def remember(self,job,path):
        if path.stat().st_size>256*1024**2:return
        with self.lock,contextlib.suppress(OSError):
            job.check()
            if self.recent:self.recent[1].unlink(missing_ok=True)
            self.recent=None
            dest=self.root/('recent'+path.suffix)
            shutil.copyfile(path,dest)
            self.recent=(job.video,dest,time.monotonic(),job.info['title'],job.meta,job.speech)
    @staticmethod
    def close_worker(proc):
        if not proc:return
        with contextlib.suppress(OSError):
            if proc.poll() is None:proc.kill()
            proc.wait()
        for stream in (proc.stdin,proc.stdout):
            with contextlib.suppress(OSError):stream.close()
    def preheat(self,force=False):
        if not self.engine or Path(self.engine).suffix.lower()=='.exe':return
        if self.standby or self.stop.is_set() or not self.node or (not force and time.monotonic()<self.warm_after):return
        self.warm_after=time.monotonic()+6
        with contextlib.suppress(OSError):
            self.standby=subprocess.Popen([python_bin(),'-I','-u','-c',STANDBY,str(self.engine)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                cwd=self.root,text=True,encoding='utf-8',errors='replace',creationflags=HIDDEN)
    def server_close(self):
        self.close_worker(self.standby)
        self.standby=None
        super().server_close()
    def handle_error(self,*args):pass
    def loop(self):
        with self.lock:self.preheat()
        while not self.stop.is_set():
            self.handle_request()
            now=time.monotonic()
            with self.lock:
                active=False
                for key,j in list(self.jobs.items()):
                    if j.info['state']=='busy':
                        active=True
                        if now-self.last>1800:j.cancel()
                    elif now-j.touched>7200 or j.info['state']=='cancelled' and now-j.touched>10:
                        shutil.rmtree(j.folder,ignore_errors=True)
                        del self.jobs[key]
                if not active and self.recent and now-self.recent[2]>1800:
                    with contextlib.suppress(OSError):self.recent[1].unlink(missing_ok=True)
                    self.recent=None
                if not active and now-self.last>300:break
                if not active:self.preheat()
        for j in list(self.jobs.values()):
            if j.info['state']=='busy':j.cancel()

def load_engine(root, folder):
    # Use the installed CLI. The optional verified archive supports the original warm worker.
    executable=tool('yt-dlp')
    if executable:return Path(executable)
    sidecar=folder/'yt-dlp.pyz'
    if sidecar.is_file() and sidecar.stat().st_size<16*1024*1024:
        data=sidecar.read_bytes()
        if hashlib.sha256(data).hexdigest()==SHA:
            engine=root/'yt-dlp.pyz'
            engine.write_bytes(data)
            return engine
    return None

def open_app():
    with tempfile.TemporaryDirectory(prefix='SoundDrop-',ignore_cleanup_errors=True) as tmp:
        root=Path(tmp).resolve()
        source=Path(sys.argv[0]).resolve()
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as package:
                page=package.read('SoundDrop.html')
        else:
            page=source.with_name('SoundDrop.html').read_bytes()
        engine=load_engine(root, source.parent)
        with App(root,page,engine) as server:
            enabled=bool(server.engine and server.node)
            server.page=page.replace(b'__LINK_READY__',b'yes' if enabled else b'no')
            if '--check' in sys.argv:
                print('FFmpeg',bool(server.ff),'FFprobe',bool(server.probe),'Node',bool(server.node),'yt-dlp',bool(server.engine),flush=True)
                return
            if '--headless' in sys.argv:print(server.url,flush=True)
            elif not webbrowser.open(server.url,new=2):
                raise RuntimeError('Open this page in your browser while the app runs\n'+server.url)
            server.loop()

if __name__=='__main__':
    try:open_app()
    except Exception as exc:
        if sys.stderr:raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,str(exc),'SoundDrop',16)

