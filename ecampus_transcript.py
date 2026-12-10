from hashlib import sha256
from pathlib import Path
from pickle import UnpicklingError
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import urlopen

NO_CONSOLE = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
FORMATS = ('.md', '.txt', '.srt', '.vtt')
MODELS = ('tiny', 'base', 'small', 'medium')
MODEL_DIR = Path.home() / '.cache' / 'whisper'


class ModelRequired(RuntimeError):
    pass


def model_path(name):
    if name not in MODELS:
        raise ValueError('지원하지 않는 Whisper 모델입니다.')
    return MODEL_DIR / f'{name}.pt'


def installed_model(name):
    path = model_path(name)
    try:
        return path.stat().st_size > 0 and path.is_file()
    except OSError:
        return False


def download_model(name, progress):
    target = model_path(name)
    try:
        import whisper
    except ImportError as error:
        raise RuntimeError('이 Python 환경에 openai-whisper를 먼저 설치해 주세요.') from error
    url = whisper._MODELS[name]
    expected = url.split('/')[-2]
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.lecture-model-', dir=target.parent) as directory:
        draft = Path(directory) / target.name
        digest = sha256()
        with urlopen(url, timeout=30) as response, draft.open('wb') as stream:
            total = int(response.headers.get('Content-Length') or 0)
            received = 0
            while chunk := response.read(1024 * 1024):
                stream.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                progress(received, total)
        if digest.hexdigest() != expected:
            raise RuntimeError('모델 파일 검증에 실패했습니다. 다시 설치해 주세요.')
        draft.replace(target)


def timestamp(seconds):
    hours, remainder = divmod(max(0, int(seconds)), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}'


def subtitle_time(seconds, separator):
    milliseconds = max(0, round(seconds * 1000))
    return f'{timestamp(milliseconds // 1000)}{separator}{milliseconds % 1000:03}'


def transcript_text(title, segments, extension):
    if extension in ('.srt', '.vtt'):
        cues = []
        for segment in segments:
            text = ' '.join(segment['text'].split())
            if not text:
                continue
            start, end = segment['start'], max(segment['end'], segment['start'] + .1)
            separator = ',' if extension == '.srt' else '.'
            timing = f'{subtitle_time(start, separator)} --> {subtitle_time(end, separator)}'
            index = f'{len(cues) + 1}\n' if extension == '.srt' else ''
            cues.append(f'{index}{timing}\n{text}')
        if not cues:
            raise RuntimeError('전사할 발화를 찾지 못했습니다.')
        return ('WEBVTT\n\n' if extension == '.vtt' else '') + '\n\n'.join(cues) + '\n'

    groups = []
    for segment in segments:
        text = ' '.join(segment['text'].split())
        if not text:
            continue
        start = segment['start']
        if not groups or start - groups[-1][0] >= 30:
            groups.append((start, []))
        groups[-1][1].append(text)
    if not groups:
        raise RuntimeError('전사할 발화를 찾지 못했습니다.')

    markdown = extension == '.md'
    lines = [f'# {title}' if markdown else title]
    for start, texts in groups:
        label = timestamp(start)
        lines.append(f'## {label}\n\n' + ' '.join(texts) if markdown
                     else f'[{label}] ' + ' '.join(texts))
    return '\n\n'.join(lines) + '\n'


def write_text_once(path, text):
    with TemporaryDirectory(prefix='.ecampus-text-', dir=path.parent) as directory:
        draft = Path(directory) / path.name
        draft.write_text(text, encoding='utf-8')
        try:
            draft.rename(path)
        except FileExistsError:
            if not path.is_file():
                raise


class LocalWhisper:
    def __init__(self, ffmpeg, name='base'):
        checkpoint = model_path(name)
        if not installed_model(name):
            raise ModelRequired(f'설정에서 Whisper {name} 모델을 설치해 주세요.')
        try:
            import numpy
            import torch
            import whisper
        except ImportError as error:
            raise RuntimeError('이 Python 환경에 openai-whisper가 필요합니다.') from error

        self.ffmpeg = ffmpeg
        self.numpy = numpy
        self.torch = torch
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        if self.device == 'cpu':
            torch.set_num_threads(min(6, torch.get_num_threads()))
        try:
            self.model = whisper.load_model(str(checkpoint), device=self.device)
        except (OSError, RuntimeError, ValueError, EOFError, UnpicklingError) as error:
            if isinstance(error, torch.cuda.OutOfMemoryError):
                raise ModelRequired(f'Whisper {name} 모델을 실행할 메모리가 부족합니다. 설정에서 더 작은 모델을 선택해 주세요.') from error
            raise ModelRequired(f'Whisper {name} 모델을 열 수 없습니다. 설정에서 모델을 다시 설치해 주세요.') from error

    def segments(self, source, language=None):
        decoded = subprocess.run([self.ffmpeg, '-nostdin', '-v', 'error', '-i', str(source),
                                  '-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', 'pipe:1'],
                                 capture_output=True, creationflags=NO_CONSOLE, timeout=180)
        if decoded.returncode or not decoded.stdout:
            raise RuntimeError('저장한 음성에서 전사할 오디오를 읽지 못했습니다.')
        samples = self.numpy.frombuffer(decoded.stdout, dtype=self.numpy.int16).astype(self.numpy.float32)
        samples /= 32768.0
        result = self.model.transcribe(samples, task='transcribe', language=language,
                                       verbose=None, fp16=self.device == 'cuda')
        return [{key: segment[key] for key in ('start', 'end', 'text')} for segment in result['segments']]

