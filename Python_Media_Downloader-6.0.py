from __future__ import annotations
import os, sys, uuid, signal, subprocess, threading, queue, re, shutil, importlib.util
from typing import Optional
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk

_POLL, _MAXLINES = (50, 4000)
_ACC, _ACCH = ('#1f538d', '#14375e')
_NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_NT = os.name == 'nt'
_BAD = re.compile(r'[^\w \-_.]')
_PROBE_TIMEOUT = 120
_REENABLE = object()
_MEDIA_EXTS = frozenset({
    '.mp4', '.mkv', '.webm', '.mov', '.avi', '.flv', '.wmv',
    '.ts', '.m4v', '.3gp', '.m4a', '.mp3', '.opus', '.ogg',
    '.wav', '.flac', '.aac',
})
_WIN_RESERVED = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in range(1, 10)),
    *(f'LPT{i}' for i in range(1, 10)),
})
_BROWSERS = (
    'brave', 'chrome', 'chromium', 'edge', 'firefox',
    'opera', 'safari', 'vivaldi', 'whale',
)


class App(ctk.CTk):

    def __init__(self):
        super().__init__()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._q: queue.Queue = queue.Queue()
        self._quitting = False
        self._gen = 0
        self.title('Python Media Downloader 6.0')
        self.geometry(
            f'{self.winfo_screenwidth() // 2}x{self.winfo_screenheight() // 2}'
        )
        self.protocol('WM_DELETE_WINDOW', self._quit)
        base = (
            os.path.dirname(sys.executable)
            if getattr(sys, 'frozen', False)
            else os.path.dirname(os.path.abspath(__file__))
        )
        self.dl = os.path.join(base, 'Downloads')
        self._ui()
        self.after(_POLL, self._drain)

    def _ui(self):
        P = dict(padx=8, pady=3)
        self.url = ctk.CTkEntry(self, placeholder_text='URL')
        self.url.pack(fill='x', padx=8, pady=(8, 3))

        r1 = ctk.CTkFrame(self)
        r1.pack(fill='x', **P)
        ctk.CTkButton(
            r1,
            text='Update',
            width=70,
            fg_color='transparent',
            border_width=1,
            text_color=('gray10', '#DCE4EE'),
            command=lambda: self._go(self._update),
        ).pack(side='left', padx=4)
        ctk.CTkButton(
            r1,
            text='Download Best',
            fg_color=_ACC,
            hover_color=_ACCH,
            command=lambda: self._go(self._best),
        ).pack(side='left', fill='x', expand=True, padx=4)

        self.name = ctk.CTkEntry(self, placeholder_text='Output name (optional)')
        self.name.pack(fill='x', **P)

        self.log = ctk.CTkTextbox(self, wrap='word', state='disabled')
        self.log.pack(fill='both', expand=True, **P)

        r2 = ctk.CTkFrame(self)
        r2.pack(fill='x', **P)
        ctk.CTkButton(
            r2, text='Formats', width=70, command=lambda: self._go(self._formats)
        ).pack(side='left', padx=4)
        self.fid = ctk.CTkEntry(r2, placeholder_text='Format ID')
        self.fid.pack(side='left', fill='x', expand=True, padx=4)
        ctk.CTkButton(
            r2,
            text='Download',
            width=80,
            command=lambda: self._go(self._manual),
        ).pack(side='left', padx=4)

        rc = ctk.CTkFrame(self)
        rc.pack(fill='x', padx=8, pady=(3, 8))
        self._ck = ctk.CTkEntry(rc, placeholder_text='Cookies')
        self._ck.pack(side='left', fill='x', expand=True, padx=(4, 4))
        self._ck_btn = ctk.CTkButton(
            rc, text='…', width=30, command=self._pick_ck
        )
        self._ck_btn.pack(side='left', padx=(0, 4))

        self._btns = (
            self.url,
            self.name,
            self._ck,
            self._ck_btn,
            *r1.winfo_children(),
            *r2.winfo_children(),
        )

    def _pick_ck(self):
        p = filedialog.askopenfilename(
            title='Cookies file',
            filetypes=[('Text files', '*.txt'), ('All files', '*.*')],
        )
        if p:
            self._ck.delete(0, 'end')
            self._ck.insert(0, p)

    @staticmethod
    def _ck_args(v: str) -> list[str]:
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
            v = v[1:-1].strip()
        if not v:
            return []
        expanded = os.path.expanduser(v)
        if os.path.isfile(expanded):
            return ['--cookies', expanded]
        low = v.lower()
        is_browser_spec = any(
            low.startswith((b + ':', b + '+')) for b in _BROWSERS
        )
        looks_like_path = (
            expanded != v
            or v.startswith(('~', '/', '\\', '.'))
            or (len(v) >= 2 and v[1] == ':' and v[0].isalpha())
            or low.endswith('.txt')
            or (('/' in v or '\\' in v) and not is_browser_spec)
        )
        if looks_like_path:
            raise FileNotFoundError(f'Cookies file not found: {expanded}')
        return ['--cookies-from-browser', v]

    def _get_ck(self, v: str) -> Optional[list[str]]:
        try:
            return self._ck_args(v)
        except FileNotFoundError as e:
            self._put(f'[error] {e}\n')
            return None

    @staticmethod
    def _san(t: str, *, strip_ext: bool = False) -> str:
        t = t.strip()
        if strip_ext:
            root, ext = os.path.splitext(t)
            if ext.lower() in _MEDIA_EXTS:
                t = root
        c = _BAD.sub('', t).strip(' .')
        if not c:
            return ''
        if _NT and c.split('.', 1)[0].upper() in _WIN_RESERVED:
            c = f'_{c}'
        return c

    def _go(self, fn):
        snap = dict(
            url=self.url.get().strip(),
            fid=self.fid.get().strip(),
            name=self.name.get().strip(),
            ck=self._ck.get().strip(),
        )
        self._stop.clear()
        self._clear()
        self.focus_set()
        self._state('disabled')
        self._gen += 1
        gen = self._gen

        def _wrapper():
            try:
                if not self._stop.is_set():
                    fn(snap)
            finally:
                self._q.put((_REENABLE, gen))

        threading.Thread(target=_wrapper, daemon=True).start()

    def _state(self, s):
        for w in self._btns:
            try:
                w.configure(state=s)
            except Exception:
                pass

    def _put(self, t: str):
        if not self._stop.is_set():
            self._q.put(t)

    def _clear(self):
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')

    def _drain(self):
        if self._quitting:
            return
        try:
            buf: list = []
            try:
                while True:
                    buf.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if buf:
                reenable = False
                text_parts: list[str] = []
                for item in buf:
                    if isinstance(item, tuple) and item[0] is _REENABLE:
                        if item[1] == self._gen:
                            reenable = True
                    else:
                        text_parts.append(item)
                if text_parts:
                    raw = ''.join(text_parts)
                    self.log.configure(state='normal')
                    try:
                        try:
                            self.log.insert('end', raw)
                        except tk.TclError:
                            safe = ''.join(
                                c if ord(c) <= 0xFFFF else '\uFFFD' for c in raw
                            )
                            self.log.insert('end', safe)
                        end_idx = self.log.index('end-1c')
                        line_str, col_str = end_idx.split('.')
                        num_lines = int(line_str) - (1 if col_str == '0' else 0)
                        if num_lines > _MAXLINES:
                            self.log.delete(
                                '1.0', f'{num_lines - _MAXLINES + 1}.0'
                            )
                        self.log.see('end')
                    finally:
                        self.log.configure(state='disabled')
                if reenable:
                    self._state('normal')
        except Exception:
            pass
        finally:
            if not self._quitting:
                try:
                    self.after(_POLL, self._drain)
                except Exception:
                    pass

    def _mkdir(self) -> bool:
        try:
            os.makedirs(self.dl, exist_ok=True)
            return True
        except OSError as e:
            self._put(f'[error] Cannot create download folder {self.dl}: {e}\n')
            return False

    @staticmethod
    def _which_yt() -> Optional[str]:
        search_path = os.pathsep.join(
            p for p in (os.path.dirname(sys.executable), os.environ.get('PATH', '')) if p
        )
        return shutil.which('yt-dlp', path=search_path)

    @classmethod
    def _yt_cmd(cls) -> list[str]:
        yt = cls._which_yt()
        if yt:
            return [yt]
        if not getattr(sys, 'frozen', False):
            importlib.invalidate_caches()
            if importlib.util.find_spec('yt_dlp') is not None:
                return [sys.executable, '-m', 'yt_dlp']
        return ['yt-dlp']

    def _spawn(self, cmd, *, split_err=False):
        kw: dict = dict(
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if split_err else subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
        if _NT:
            kw['creationflags'] = _NOWIN
        else:
            kw['start_new_session'] = True
        with self._lock:
            if self._stop.is_set():
                return None
            self._proc = subprocess.Popen(cmd, **kw)
            return self._proc

    def _run(self, cmd) -> bool:
        try:
            p = self._spawn(cmd)
            if not p:
                return False
            for line in iter(p.stdout.readline, ''):
                if self._stop.is_set():
                    break
                self._put(line)
            p.stdout.close()
            if self._stop.is_set() and p.poll() is None:
                self._kill_proc(p, wait=True)
                return False
            try:
                rc = p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._kill_proc(p, wait=True)
                self._put(f'[error] Process timed out waiting to exit: {cmd[0]}\n')
                rc = -1
            return rc == 0
        except FileNotFoundError:
            self._put(f'[error] Executable not found: {cmd[0]}\n')
            return False
        except Exception as e:
            self._put(f'[error] Failed to run {cmd[0]}: {e}\n')
            return False
        finally:
            with self._lock:
                self._proc = None

    def _probe(self, cmd) -> tuple[bool, Optional[str]]:
        try:
            p = self._spawn(cmd, split_err=True)
            if not p:
                return False, None
            try:
                out, err = p.communicate(timeout=_PROBE_TIMEOUT)
            except subprocess.TimeoutExpired:
                self._kill_proc(p, wait=True)
                self._put(f'[error] Probe timed out after {_PROBE_TIMEOUT}s.\n')
                return False, None
            if self._stop.is_set():
                return False, None
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            titles = [ln for ln in lines if ln != 'NA']
            err_msg = (err or '').strip()
            if titles:
                if p.returncode and err_msg:
                    self._put(err_msg + '\n')
                return True, titles[0]
            if p.returncode or not lines:
                if err_msg:
                    self._put(err_msg + '\n')
                elif p.returncode:
                    self._put(f'[error] Probe failed (exit code {p.returncode}).\n')
                else:
                    self._put('[error] No playable media found at URL.\n')
                return False, None
            return True, None
        except FileNotFoundError:
            self._put(f'[error] Executable not found: {cmd[0]}\n')
            return False, None
        except Exception as e:
            self._put(f'[error] Probe failed: {e}\n')
            return False, None
        finally:
            with self._lock:
                self._proc = None

    @staticmethod
    def _kill_proc(p, *, wait=True):
        try:
            if _NT:
                subprocess.call(
                    ['taskkill', '/F', '/T', '/PID', str(p.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_NOWIN,
                )
            else:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except OSError:
                    p.kill()
            if wait:
                p.wait(timeout=5)
        except Exception:
            pass

    def _update(self, snap: dict):
        yt_exe = self._which_yt()
        if yt_exe:
            if self._run([yt_exe, '-U']):
                return
        elif getattr(sys, 'frozen', False):
            if self._run(['yt-dlp', '-U']):
                return
        if not getattr(sys, 'frozen', False):
            self._run(
                [
                    sys.executable,
                    '-m',
                    'pip',
                    'install',
                    '-U',
                    '--progress-bar',
                    'off',
                    'yt-dlp[default]',
                ]
            )

    def _formats(self, snap: dict):
        u = snap['url']
        if not u:
            return
        ck = self._get_ck(snap['ck'])
        if ck is None:
            return
        self._run(
            [
                *self._yt_cmd(),
                '--no-playlist',
                '--playlist-items',
                '1',
                '--no-cache-dir',
                *ck,
                '-F',
                '--',
                u,
            ]
        )

    def _manual(self, snap: dict):
        u, f = snap['url'], snap['fid']
        if not u or not f:
            return
        ck = self._get_ck(snap['ck'])
        if ck is None:
            return
        if not self._mkdir():
            return
        n = self._san(snap['name'], strip_ext=True)
        out_name = f"{n}%(playlist_index&_{}|)s" if n else '%(title)s'
        tmpl = os.path.join(self.dl, f'{out_name}.%(ext)s')
        cmd = [
            *self._yt_cmd(),
            '--no-playlist',
            '--newline',
            '--no-cache-dir',
            *ck,
            '-f',
            f,
            '-o',
            tmpl,
            '--merge-output-format',
            'mkv',
            '--',
            u,
        ]
        self._run(cmd)

    def _best(self, snap: dict):
        u = snap['url']
        if not u:
            return
        ck = self._get_ck(snap['ck'])
        if ck is None:
            return
        if not self._mkdir():
            return
        yt = self._yt_cmd()
        ok, probe_title = self._probe(
            [
                *yt,
                '--flat-playlist',
                '--ignore-errors',
                '--print',
                'playlist_title',
                '--no-warnings',
                '--playlist-items',
                '1',
                '--skip-download',
                *ck,
                '--',
                u,
            ]
        )
        if self._stop.is_set() or not ok:
            return
        n = self._san(snap['name'], strip_ext=True)
        fmt = ['-f', 'bestvideo+bestaudio/best', '--merge-output-format', 'mkv']
        base = [*yt, '--newline', '--no-cache-dir', *ck, *fmt]
        if probe_title:
            folder = n or self._san(probe_title) or f'pl_{uuid.uuid4().hex[:6]}'
            tn = (
                f'{n}_%(autonumber)03d.%(ext)s'
                if n
                else '%(playlist_index)03d_%(title)s.%(ext)s'
            )
            self._run(
                base
                + [
                    '--yes-playlist',
                    '-o',
                    os.path.join(self.dl, folder, tn),
                    '--',
                    u,
                ]
            )
        else:
            out_name = f"{n}%(playlist_index&_{}|)s" if n else '%(title)s'
            self._run(
                base
                + [
                    '--no-playlist',
                    '-o',
                    os.path.join(self.dl, f'{out_name}.%(ext)s'),
                    '--',
                    u,
                ]
            )

    def _quit(self):
        self._quitting = True
        self._stop.set()
        self.withdraw()
        with self._lock:
            p = self._proc
        if p and p.poll() is None:
            self._kill_proc(p, wait=True)
        self.destroy()
        sys.exit(0)


if __name__ == '__main__':
    App().mainloop()
