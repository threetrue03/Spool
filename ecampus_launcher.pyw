import ctypes
import os
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

import ecampus_setup as setup
from ecampus_transcript import installed_model


PAPER = '#f7f6f0'
INK = '#1c2119'
MUTED = '#555a50'
LINE = '#dcded3'
GREEN = '#ddf1a5'
OLIVE = '#34362a'
FONT = 'Malgun Gothic'
MODEL = 'base'


class Launcher:
    def __init__(self, root):
        self.root = root
        self.events = Queue()
        self.status = {}
        self.busy = False
        self.retry = None
        self.progress_visible = False
        self.reel = tk.PhotoImage(file=setup.ROOT / 'spool-launcher-reel.png')
        root.title('Spool 시작')
        root.iconbitmap(default=str(setup.ROOT / 'spool-logo.ico'))
        root.resizable(False, False)
        root.protocol('WM_DELETE_WINDOW', self.close)

        cover = tk.Frame(root, width=self.reel.width(), height=426, bg=OLIVE)
        cover.pack(side='left', fill='y')
        cover.pack_propagate(False)
        self.label(cover, 'Spool', size=26, bold=True, color=PAPER, bg=OLIVE).pack(anchor='w', padx=24, pady=(12, 0))
        tk.Label(cover, image=self.reel, background=OLIVE, borderwidth=0).pack(expand=True)
        self.label(cover, '강의를 읽을 수 있게', size=12, color='#e4e7d7', bg=OLIVE).pack(anchor='w', padx=25, pady=(0, 22))

        panel = tk.Frame(root, bg=PAPER, padx=26, pady=20)
        panel.pack(side='left', fill='both', expand=True)
        panel.columnconfigure(0, minsize=360, weight=1)
        panel.rowconfigure(4, minsize=59, weight=1)
        self.label(panel, 'Spool 시작하기', size=20, bold=True).grid(sticky='w')
        self.summary = self.label(panel, '', color=MUTED, wrap=360)
        self.summary.grid(sticky='w', pady=(4, 14))

        checks = tk.Frame(panel, bg=LINE, pady=1)
        checks.grid(sticky='ew')
        self.states = {}
        for name in setup.COMPONENTS:
            row = tk.Frame(checks, bg=PAPER, pady=4)
            row.pack(fill='x', pady=(0, 1))
            self.label(row, name).pack(side='left')
            indicator = self.label(row, '확인 중', color=MUTED)
            indicator.pack(side='right')
            self.states[name] = indicator

        model_row = tk.Frame(panel, bg=PAPER)
        model_row.grid(sticky='ew', pady=(10, 0))
        self.label(model_row, 'Whisper base', bold=True).pack(anchor='w')
        self.model_hint = self.label(model_row, '', size=9, color=MUTED)
        self.model_hint.pack(side='left')
        self.model_button = self.button(model_row, '모델 받기', self.get_model)
        self.model_button.pack(side='right')

        status_area = tk.Frame(panel, bg=PAPER, height=59)
        status_area.grid(sticky='nsew', pady=(6, 0))
        status_area.pack_propagate(False)
        self.message = self.label(status_area, '', size=9, color=MUTED, wrap=360)
        self.message.pack(anchor='w', fill='x')
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('Spool.Horizontal.TProgressbar', background=GREEN, troughcolor='#e8e9e1',
                        bordercolor=LINE, lightcolor=GREEN, darkcolor=GREEN, thickness=6)
        self.progress = ttk.Progressbar(status_area, style='Spool.Horizontal.TProgressbar')

        actions = tk.Frame(panel, bg=PAPER)
        actions.grid(sticky='ew')
        self.secondary = self.button(actions, '다시 확인', self.refresh)
        self.secondary.pack(side='left')
        self.log = self.button(actions, '로그 열기', self.open_log)
        self.primary = self.button(actions, '확인 중', self.act, primary=True)
        self.primary.pack(side='right')
        self.refresh()
        root.update_idletasks()
        width, height = root.winfo_reqwidth(), root.winfo_reqheight()
        left = max(0, (root.winfo_screenwidth() - width) // 2)
        top = max(0, (root.winfo_screenheight() - height) // 2)
        root.geometry(f'+{left}+{top}')
        root.after(40, self.receive)

    @staticmethod
    def label(parent, text, *, size=10, bold=False, color=INK, bg=PAPER, wrap=0):
        return tk.Label(parent, text=text, bg=bg, fg=color, font=(FONT, size, 'bold' if bold else 'normal'),
                        justify='left', anchor='w', wraplength=wrap, borderwidth=0, padx=0, pady=0)

    @staticmethod
    def button(parent, text, command, primary=False):
        button = tk.Button(parent, text=text, command=command, bg=GREEN if primary else PAPER,
                           fg=INK, activebackground='#edf4d8', activeforeground=INK, disabledforeground=MUTED,
                           font=(FONT, 10, 'bold' if primary else 'normal'), padx=12, pady=5,
                           relief='flat', borderwidth=0, highlightthickness=1, highlightbackground=LINE,
                           highlightcolor='#627933', cursor='hand2', takefocus=True)
        button.bind('<Return>', lambda _event: button.invoke())
        return button

    def report(self, text, percent=None):
        self.events.put(('progress', (text, percent)))

    def run(self, action, message, progress=False):
        if self.busy:
            return
        self.busy, self.retry = True, None
        self.progress_visible = progress
        self.log.pack_forget()
        self.show_progress(message, None)
        self.render()

        def work():
            try:
                self.events.put(('done', action()))
            except (OSError, RuntimeError, ValueError) as error:
                self.events.put(('error', (str(error), action, progress)))

        Thread(target=work, daemon=True).start()

    def show_progress(self, text, percent):
        self.message.config(text=text, fg=MUTED)
        if self.progress_visible:
            self.progress.pack(fill='x', pady=5)
            if percent is None and self.progress['mode'] != 'indeterminate':
                self.progress.configure(mode='indeterminate')
                self.progress.start(14)
            elif percent is not None:
                self.progress.stop()
                self.progress.configure(mode='determinate', value=percent)

    def receive(self):
        try:
            while True:
                event, value = self.events.get_nowait()
                if event == 'progress':
                    self.show_progress(*value)
                    continue
                if event == 'hide':
                    self.root.withdraw()
                    continue
                if event == 'done' and value is None:
                    self.root.destroy()
                    return
                self.busy = False
                self.progress.stop()
                self.progress.configure(mode='determinate', value=0)
                self.progress.pack_forget()
                if event == 'done':
                    self.status = value
                    self.message.config(text='')
                else:
                    text, action, progress = value
                    self.retry = (action, '다시 시도하는 중', progress)
                    self.message.config(text=text, fg='#943925')
                    if setup.LOG.is_file():
                        self.log.pack(side='left', padx=6)
                self.render()
        except Empty:
            self.root.after(40, self.receive)

    def render(self):
        ready = bool(self.status) and all(self.status.values())
        model_ready = installed_model(MODEL)
        self.summary.config(text=('Spool을 열 수 있습니다.' if ready else
                                  '앱 실행에 필요한 구성 요소를 준비합니다.'))
        for name, indicator in self.states.items():
            available = self.status.get(name)
            indicator.config(text=('준비됨' if available else '설치 필요' if available is False else '확인 중'),
                             fg='#43602c' if available else MUTED)
        self.model_hint.config(text='설치됨' if model_ready else '기본 추천 모델 · 약 145 MB')
        self.model_button.config(state='normal' if ready and not model_ready and not self.busy else 'disabled')
        self.secondary.config(state='disabled' if self.busy else 'normal')
        self.primary.config(text=('진행 중' if self.busy else '다시 시도' if self.retry else
                                  'Spool 열기' if ready else '필수 구성 설치'),
                            state='disabled' if self.busy else 'normal')

    def refresh(self):
        self.run(lambda: setup.inspect()[1], '실행 환경을 확인하는 중')

    def act(self):
        if self.retry:
            self.run(*self.retry)
        elif self.status and all(self.status.values()):
            self.run(lambda: setup.open_app(lambda: self.events.put(('hide', None))), 'Spool을 여는 중', True)
        else:
            self.run(lambda: setup.install(self.report), '필수 구성 설치를 준비하는 중', True)

    def get_model(self):
        def update(received, total):
            size = f'{received / 1_000_000:.1f} MB'
            if total and received >= total:
                self.report('다운로드한 모델을 확인하는 중', 100)
            else:
                self.report(f'Whisper base 받는 중  {size}' + (f' / {total / 1_000_000:.1f} MB' if total else ''),
                            received * 100 / total if total else None)

        def download():
            setup.download(MODEL, update)
            return self.status

        self.run(download, 'Whisper base 다운로드를 준비하는 중', True)

    @staticmethod
    def open_log():
        os.startfile(setup.LOG)

    def close(self):
        if not self.busy:
            self.root.destroy()


def main():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    mutex = kernel.CreateMutexW(None, False, r'Local\SpoolLauncher')
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        ctypes.windll.user32.MessageBoxW(None, 'Spool 또는 런처가 이미 열려 있습니다.', 'Spool', 0x40)
        return
    root = tk.Tk()
    Launcher(root)
    root.mainloop()


if __name__ == '__main__':
    main()
