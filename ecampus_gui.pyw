from base64 import b64encode
import ctypes
import json
import os
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from ecampus_audio import (HOME_PAGE, BrowserDisconnected, audio_tools, course_folder, course_info,
                           course_path, lesson_name, open_browser, return_to_course, safe_name)
from ecampus_courses import SCHOOLS, CourseLibrary, archive_transcripts, available_formats
from ecampus_transcript import (FORMATS, MODELS, LocalWhisper, ModelRequired, download_model,
                                installed_model, transcript_text, write_text_once)


APP_NAME = 'Spool'


class CourseUnavailable(RuntimeError):
    pass


class App:
    def __init__(self, folder_dialog, open_dialog=None, save_dialog=None, library_path=None):
        self.folder_dialog = folder_dialog
        self.open_dialog = open_dialog
        self.save_dialog = save_dialog
        self.lock = Lock()
        self.stop_requested = Event()
        self.window = None
        self.context = self.browser = None
        self.profile = None
        self.browser_course = ''
        self.course = self.list_url = ''
        self.weeks = []
        self.folder = None
        self.custom_folder = None
        self.extension = '.md'
        self.language = None
        self.keep_audio = False
        self.items = []
        self.scan_id = 0
        self.busy = self.notice = ''
        self.maximized = False
        self.library = CourseLibrary(library_path)
        self.model = self.library.data.get('model', 'base')
        if self.model not in MODELS:
            self.model = 'base'
        self.model_issue = ''
        self.model_notice = ''
        self.model_progress = None
        school = self.library.data.get('university')
        self.university = school if school in SCHOOLS else 'konkuk'
        self.active_id = None
        self.source_name = ''
        self._load_course(self.library.get(self.library.data['active'].get(self.university)))

    def snapshot(self):
        with self.lock:
            return {
                'connected': self.browser is not None, 'busy': self.busy, 'notice': self.notice,
                'can_reopen': bool(self.list_url), 'model': self.model, 'model_issue': self.model_issue,
                'model_notice': self.model_notice, 'model_progress': self.model_progress,
                'models': {name: installed_model(name) for name in MODELS},
                'theme': self.library.data.get('theme', 'dark'),
                'sidebar_open': self.library.data.get('sidebar_open', True),
                'course': self.course, 'weeks': len(self.weeks), 'folder': str(self.folder or ''),
                'scan_id': self.scan_id, 'extension': self.extension,
                'language': self.language or '', 'keep_audio': self.keep_audio,
                'local': bool(self.items and not self.list_url),
                'university': self.university, 'active_course': self.active_id,
                'courses': [self._course_view({**course, 'items': self.items} if course['id'] == self.active_id else course)
                            for course in self.library.courses
                            if course['school'] == self.university],
                'items': [dict(item) for item in self.items],
            }

    @staticmethod
    def _course_view(course):
        lessons = [{'id': item['id'], 'name': item['stem'], 'ready': bool(item.get('outputs'))}
                   for item in course['items']]
        return {'id': course['id'], 'name': course['name'], 'lessons': lessons,
                'completed': sum(lesson['ready'] for lesson in lessons)}

    def _load_course(self, course):
        self.active_id = course['id'] if course else None
        self.course = course['name'] if course else ''
        self.source_name = course['source_name'] if course else ''
        self.storage_key = course.get('storage_key', safe_name(course['name'])) if course else ''
        self.list_url = course['list_url'] if course else ''
        self.weeks = list(course['weeks']) if course else []
        self.folder = Path(course['folder']) if course else self.custom_folder
        if course:
            self.extension, self.language, self.keep_audio = (course['extension'], course['language'], course['keep_audio'])
        self.items = [dict(item) for item in course['items']] if course else []
        self._refresh_outputs(preserve_failures=True)
        self.library.data['active'][self.university] = self.active_id

    def _commit(self):
        course = self.library.get(self.active_id)
        if course:
            course.update(name=self.course, source_name=self.source_name, list_url=self.list_url,
                          weeks=list(self.weeks), folder=str(self.folder), items=[dict(item) for item in self.items],
                          extension=self.extension, language=self.language, keep_audio=self.keep_audio,
                          storage_key=self.storage_key)
        self.library.save()

    def _add_course(self, name, kind):
        folder = self.custom_folder or course_folder(name)
        if not self.custom_folder and self.university != 'konkuk':
            folder = folder.parent / SCHOOLS[self.university] / folder.name
        occupied = {os.path.normcase(course['folder']) for course in self.library.courses}
        base, serial = folder, 2
        while os.path.normcase(str(folder)) in occupied:
            folder = base.with_name(f'{base.name} ({serial})')
            serial += 1
        course = self.library.add(name, self.university, folder, kind)
        course.update(extension=self.extension, language=self.language, keep_audio=self.keep_audio,
                      storage_key=safe_name(name))
        self.custom_folder = None
        return course

    def set_university(self, school):
        with self.lock:
            if self.busy or school not in SCHOOLS:
                return False
            if school != self.university:
                self.custom_folder = None
                self.university = self.library.data['university'] = school
                self._load_course(self.library.get(self.library.data['active'].get(school)))
                self.notice = ''
                self._commit()
            return True

    def create_course(self, name):
        name = ' '.join(str(name).split())[:80]
        if not name:
            raise ValueError('수업 이름을 입력해 주세요.')
        with self.lock:
            if self.busy:
                return None
            self._load_course(self._add_course(name, 'manual'))
            self.notice = ''
            self._commit()
            return self.active_id

    def select_course(self, course_id):
        with self.lock:
            course = self.library.get(course_id)
            if not course or self.busy or course['school'] != self.university:
                return False
            if course_id != self.active_id:
                self.custom_folder = None
                self._load_course(course)
                self.notice = ''
                self._commit()
            return True

    def rename_course(self, course_id, name):
        name = ' '.join(str(name).split())[:80]
        if not name:
            raise ValueError('수업 이름을 입력해 주세요.')
        with self.lock:
            course = self.library.get(course_id)
            if not course or self.busy or course['school'] != self.university:
                return False
            course['name'] = name
            if self.active_id == course_id:
                self.course = name
            self._commit()
            return True

    def _launch(self, name, action):
        with self.lock:
            if self.busy:
                return
            self.busy, self.notice = name, ''
            self.model_issue = ''
            self.stop_requested.clear()
        Thread(target=self._work, args=(action,), daemon=True).start()

    def _work(self, action):
        try:
            action()
        except ModelRequired as error:
            with self.lock:
                self.model_issue = self.notice = str(error)
        except (OSError, RuntimeError, ValueError, SubprocessError) as error:
            with self.lock:
                self.notice = str(error)
        except Exception as error:
            with self.lock:
                self.notice = f'작업을 계속할 수 없습니다. {error}'
        finally:
            with self.lock:
                self.busy = ''

    def open_campus(self):
        if self.university != 'konkuk':
            raise RuntimeError('숭실대학교 LMS 연동은 구현 예정입니다.')
        self._launch('opening', self._connect)

    def _connect(self):
        if self.browser is not None:
            try:
                self.browser.minimize(False)
                self.browser_course = ''
                return
            except BrowserDisconnected:
                self._disconnect()
        self._launch_browser()

    def _launch_browser(self, page=HOME_PAGE):
        if self.profile is None:
            self.profile = TemporaryDirectory(prefix='ecampus-chrome-', ignore_cleanup_errors=True)
        context = open_browser(self.profile.name, page)
        browser = context.__enter__()
        try:
            guide = Path(__file__).with_name('ecampus_guide.js').read_text(encoding='utf-8')
            browser.install_guide(guide)
        except Exception:
            context.__exit__(None, None, None)
            raise
        with self.lock:
            self.context, self.browser = context, browser

    def _set_notice(self, notice):
        with self.lock:
            self.notice = notice

    def _restore_course(self):
        if not course_path(self.list_url):
            raise CourseUnavailable('Chrome에서 이 과목을 열고 강의 목록을 불러와 주세요.')
        if self.browser is None:
            self._set_notice('e캠퍼스 연결이 끊겨 Chrome을 다시 여는 중입니다.')
            self._launch_browser(self.list_url)
        elif self.browser_course != self.source_name:
            self.browser.navigate(self.list_url)

        deadline = monotonic() + 150
        prompt = False
        while not self.stop_requested.is_set() and monotonic() < deadline:
            # The saved address can redirect to login or the most recently viewed course.
            if course_path(self.browser.js('location.href')) and self.browser.js(
                    'document.querySelector("#eclass_subject_change")?.innerText.trim()') == self.source_name:
                course_info(self.browser)
                self.browser.minimize(True)
                self.browser_course = self.source_name
                self._set_notice('')
                return
            if not prompt and monotonic() > deadline - 4:
                self.browser.minimize(False)
                self._set_notice('Chrome에서 로그인하고 같은 과목의 온라인강의를 열면 이어서 전사합니다.')
                prompt = True
            self.stop_requested.wait(.5)
        if self.stop_requested.is_set():
            raise CourseUnavailable('대기열이 중지되었습니다.')
        raise CourseUnavailable('e캠퍼스 연결을 복구하지 못했습니다. Chrome에서 이 과목을 열고 다시 시도해 주세요.')

    def _collect_audio(self, item, output, ffmpeg, ffprobe):
        for attempt in range(2):
            try:
                if (self.browser is None or self.browser_course != self.source_name
                        or not course_path(self.browser.js('location.href'))):
                    self.browser_course = ''
                    self._restore_course()
                rows = self.browser.rows_for(item['week'])
                row = next((row for row in rows if row['id'] == item['id']), None)
                if row is None:
                    raise RuntimeError('목록에서 이 차시를 찾지 못했습니다.')
                try:
                    self.browser.get_audio(row, output, ffmpeg, ffprobe)
                finally:
                    try:
                        return_to_course(self.browser, self.list_url, self.weeks[0])
                    except RuntimeError:
                        self.browser_course = ''
                return
            except BrowserDisconnected as error:
                self._disconnect()
                if attempt:
                    raise CourseUnavailable('Chrome 연결이 반복해서 끊겼습니다. 전사를 다시 시작해 주세요.') from error

    def scan(self):
        self._launch('scanning', self._scan_with_reconnect)

    def _scan_with_reconnect(self):
        try:
            self._scan()
        except BrowserDisconnected:
            self._disconnect()
            if not self.list_url:
                self._launch_browser()
                self._set_notice('Chrome을 다시 열었습니다. 로그인하고 과목의 온라인강의를 연 다음 목록을 불러와 주세요.')
                return
            self._restore_course()
            self._scan()

    def _scan(self):
        if self.university != 'konkuk':
            raise RuntimeError('숭실대학교 LMS 연동은 구현 예정입니다.')
        if self.browser is None:
            if not self.list_url:
                raise RuntimeError('e캠퍼스 브라우저를 먼저 열어 주세요.')
            self._restore_course()
        list_url, source_name, weeks = course_info(self.browser)
        items, missing = [], []
        for week in weeks:
            try:
                rows = self.browser.rows_for(week)
            except BrowserDisconnected:
                raise
            except RuntimeError:
                missing.append(week)
                continue
            for number, row in enumerate(rows, 1):
                stem = lesson_name(week, number, row['title'])
                items.append({'id': row['id'], 'week': week, 'number': number, 'stem': stem,
                              'source': '', 'status': 'queued', 'message': ''})
        if not items:
            raise RuntimeError('재생할 수 있는 차시를 찾지 못했습니다.')
        with self.lock:
            course = next((course for course in self.library.courses if course['school'] == self.university
                           and course['source_name'] == source_name), None)
            if not course:
                manual = self.library.get(self.active_id)
                course = manual if manual and manual['kind'] == 'manual' else self._add_course(source_name, 'online')
            self._load_course(course)
            course['kind'] = 'online'
            self.source_name, self.list_url, self.weeks = source_name, list_url, weeks
            saved = {item['id']: item for item in self.items}
            ordered = [saved.pop(item['id'], item) for item in items]
            self.items = ordered + list(saved.values())
            self._refresh_outputs(preserve_failures=True)
            self.scan_id += 1
            if missing:
                self.notice = '목록을 읽지 못한 주차: ' + ', '.join(f'{week}주차' for week in missing)
            self._commit()
        try:
            self.browser.minimize(True)
            self.browser_course = source_name
        except BrowserDisconnected:
            self._disconnect()

    def import_files(self):
        if self.busy:
            return
        paths = self.window.create_file_dialog(self.open_dialog, allow_multiple=True,
                                               file_types=('오디오 및 영상 (*.mp4;*.mkv;*.mov;*.webm;*.avi;*.m4a;*.mp3;*.wav;*.flac;*.aac;*.ogg;*.opus)',))
        if not paths:
            return
        with self.lock:
            if not self.active_id:
                self._load_course(self._add_course('로컬 파일', 'local'))
            names = {item['stem'].casefold() for item in self.items}
            sources = {os.path.normcase(item['source']) for item in self.items if item['source']}
            for path in paths:
                source = Path(path)
                if os.path.normcase(str(source)) in sources:
                    continue
                sources.add(os.path.normcase(str(source)))
                base = stem = safe_name(source.stem)
                serial = 2
                while stem.casefold() in names:
                    stem = f'{base} ({serial})'
                    serial += 1
                names.add(stem.casefold())
                self.items.append({'id': f'local-{uuid4().hex}', 'week': None, 'number': len(self.items) + 1,
                                   'stem': stem, 'source': str(source), 'message': '', 'status': 'queued'})
            self._refresh_outputs(preserve_failures=True)
            self.notice = ''
            self.scan_id += 1
            self._commit()
        return True

    def choose_folder(self):
        if self.busy:
            return
        paths = self.window.create_file_dialog(self.folder_dialog, directory=str(self.folder or Path.home()))
        if paths:
            with self.lock:
                self.folder = Path(paths[0])
                if not self.active_id:
                    self.custom_folder = self.folder
                self._refresh_outputs()
                if self.active_id:
                    self._commit()

    def set_format(self, extension):
        with self.lock:
            if not self.busy and extension in FORMATS and self.extension != extension:
                self.extension = extension
                self._refresh_outputs()
                if self.active_id:
                    self._commit()

    def set_language(self, language):
        with self.lock:
            if not self.busy and language in ('', 'ko', 'en', 'ja', 'zh'):
                self.language = language or None
                if self.active_id:
                    self._commit()

    def set_keep_audio(self, enabled):
        with self.lock:
            if not self.busy:
                self.keep_audio = bool(enabled)
                if self.active_id:
                    self._commit()

    def set_model(self, name):
        with self.lock:
            if not self.busy and name in MODELS:
                self.model = self.library.data['model'] = name
                self.model_issue = self.model_notice = ''
                self._commit()

    def set_appearance(self, theme, sidebar_open):
        if theme in ('light', 'dark') and isinstance(sidebar_open, bool):
            with self.lock:
                self.library.data.update(theme=theme, sidebar_open=sidebar_open)
                self._commit()

    def install_model(self):
        self._launch('installing', self._install_model)

    def _install_model(self):
        def progress(received, total):
            with self.lock:
                self.model_progress = [received, total]
        with self.lock:
            self.model_notice = ''
            self.model_progress = [0, 0]
        try:
            download_model(self.model, progress)
        except (OSError, RuntimeError, ValueError) as error:
            with self.lock:
                self.model_notice = f'모델 설치 실패 · {error}'
        else:
            with self.lock:
                self.model_notice = f'Whisper {self.model} 모델을 설치했습니다.'
        finally:
            with self.lock:
                self.model_progress = None

    def _refresh_outputs(self, preserve_failures=False):
        for item in self.items:
            filename = f'{item["stem"]}{self.extension}'
            keep_failure = preserve_failures and filename == item.get('file') and item['status'] == 'failed'
            item['file'] = filename
            item['outputs'] = available_formats(self.folder, item)
            if item['outputs'] and self.extension in item['outputs']:
                item['status'], item['message'] = 'completed', ''
            elif not keep_failure:
                item['status'], item['message'] = 'queued', ''

    def start(self, item_ids=None):
        selected = set(item_ids) if item_ids is not None else None
        self._launch('saving', lambda: self._save(selected))

    def retry(self, item_id=None):
        with self.lock:
            if self.busy:
                return
            selected = {item['id'] for item in self.items if item['status'] == 'failed'
                        and (item_id is None or item['id'] == item_id)}
        if selected:
            self._launch('saving', lambda: self._save(selected, retry=True))

    def stop(self):
        if self.busy == 'saving':
            self.stop_requested.set()
            with self.lock:
                self.notice = '현재 차시의 전사가 끝나면 대기열을 중지합니다.'

    @staticmethod
    def _segments_path(course, item, model='base', language=None):
        model = item.get('segments_model', model)
        language = item.get('segments_language', language or course['language'])
        version = '' if model == 'base' else f'.{model}'
        return (Path(course['folder']) / '.ecampus-segments' / course['storage_key'] /
                f'{item["stem"]}{version}.{language or "auto"}.json')

    def _save(self, selected=None, retry=False):
        if self.folder is None or not self.items:
            raise RuntimeError('강의 목록이나 로컬 파일을 먼저 불러와 주세요.')
        ffmpeg, ffprobe = audio_tools()
        self.folder.mkdir(parents=True, exist_ok=True)
        course = self.library.get(self.active_id)
        cache = self.folder / '.ecampus-audio-cache' / self.storage_key
        transcriber = None
        for item in self.items:
            if self.stop_requested.is_set():
                break
            if item['status'] != ('failed' if retry else 'queued'):
                continue
            if selected is not None and item['id'] not in selected:
                continue
            output = self.folder / item['file']
            if output.is_file():
                self._status(item, 'completed', '저장된 전사문이 있습니다.')
                continue
            try:
                metadata = self._segments_path(course, item)
                segments = json.loads(metadata.read_text(encoding='utf-8')) if metadata.is_file() else None
                if segments is None and not installed_model(self.model):
                    raise ModelRequired(f'전사를 시작하려면 Whisper {self.model} 모델을 설치해 주세요.')
                cached_audio = cache / f'{item["stem"]}.m4a'
                audio = Path(item['source']) if item['source'] else output.with_suffix('.m4a')
                if segments is None or (self.keep_audio and not item['source'] and not audio.is_file()):
                    if not audio.is_file() and not item['source']:
                        audio = cached_audio
                        if not audio.is_file():
                            self._status(item, 'running', '강의 음성 가져오는 중')
                            cache.mkdir(parents=True, exist_ok=True)
                            self._collect_audio(item, audio, ffmpeg, ffprobe)
                    if segments is None:
                        self._status(item, 'running', '로컬 Whisper로 전사 중')
                        if transcriber is None:
                            transcriber = LocalWhisper(ffmpeg, self.model)
                        segments = transcriber.segments(audio, self.language)
                        item['segments_model'] = self.model
                        item['segments_language'] = self.language or 'auto'
                        metadata = self._segments_path(course, item)
                text = transcript_text(output.stem, segments, output.suffix)
                if not metadata.is_file():
                    metadata.parent.mkdir(parents=True, exist_ok=True)
                    write_text_once(metadata, json.dumps(segments, ensure_ascii=False))
                if self.keep_audio and audio == cached_audio and audio.is_file() and not output.with_suffix('.m4a').exists():
                    audio.rename(output.with_suffix('.m4a'))
                write_text_once(output, text)
                self._status(item, 'completed')
                if audio == cached_audio:
                    try:
                        audio.unlink(missing_ok=True)
                        cache.rmdir()
                        cache.parent.rmdir()
                    except OSError:
                        pass
            except (CourseUnavailable, ModelRequired) as error:
                self._status(item, 'failed' if retry else 'queued', str(error))
                raise
            except (OSError, RuntimeError, ValueError, SubprocessError) as error:
                self._status(item, 'failed', str(error))
            except Exception:
                self._status(item, 'failed', '이 차시의 전사를 계속할 수 없습니다.')
                raise
        if self.stop_requested.is_set():
            with self.lock:
                self.notice = '대기열이 중지되었습니다.'

    def _status(self, item, status, message=''):
        with self.lock:
            item['status'], item['message'] = status, message
            if status in ('completed', 'failed', 'queued'):
                item['outputs'] = available_formats(self.folder, item)
                self._commit()

    def open_result(self, item_id=None):
        if self.folder is None:
            return
        path = self.folder
        if item_id is not None:
            _, _, result = self._result(item_id, self.active_id)
            if result is None:
                return
            path = result
        if path.exists():
            os.startfile(path)

    def _result(self, item_id, course_id):
        course = self.library.get(course_id or self.active_id)
        if not course or course['school'] != self.university:
            return None, None, None
        item = next((item for item in course['items'] if item['id'] == item_id), None)
        if item is None:
            return course, None, None
        folder = Path(course['folder'])
        formats = available_formats(folder, item)
        preferred = course['extension']
        extension = preferred if preferred in formats else next(iter(formats), None)
        path = folder / f'{item["stem"]}{extension}' if extension else None
        return course, item, path

    def preview(self, item_id, course_id=None):
        with self.lock:
            course, item, path = self._result(item_id, course_id)
            if path is None:
                return None
            return {'title': path.name, 'text': path.read_text(encoding='utf-8-sig'),
                    'can_export': self._segments_path(course, item).is_file(), 'filename': path.name}

    def export(self, item_id, extension, course_id=None):
        if extension not in FORMATS:
            raise ValueError('지원하지 않는 파일 형식입니다.')
        with self.lock:
            course, item, path = self._result(item_id, course_id)
            if path is None:
                return None
            metadata = self._segments_path(course, item)
            if not metadata.is_file():
                raise RuntimeError('이 전사에는 다른 형식으로 저장할 구간 정보가 없습니다.')
            output = Path(course['folder']) / f'{item["stem"]}{extension}'
            segments = json.loads(metadata.read_text(encoding='utf-8'))
            write_text_once(output, transcript_text(output.stem, segments, extension))
            item['outputs'] = available_formats(Path(course['folder']), item)
            if course['id'] == self.active_id:
                for active in self.items:
                    if active['id'] == item_id:
                        active['outputs'] = list(item['outputs'])
                        break
            self._commit()
            return output.name

    def export_course(self, course_id=None):
        with self.lock:
            course = self.library.get(course_id or self.active_id)
            if not course or course['school'] != self.university:
                return None
            course = {**course, 'items': [dict(item) for item in course['items']]}
            folder = Path(course['folder'])
            if not any(available_formats(folder, item) for item in course['items']):
                raise RuntimeError('이 수업에 내보낼 전사문이 아직 없습니다.')
        paths = self.window.create_file_dialog(self.save_dialog, directory=str(folder),
                                               save_filename=f'{safe_name(course["name"])} 전사문.zip',
                                               file_types=('ZIP 파일 (*.zip)',))
        if not paths:
            return None
        target = Path(paths[0])
        if target.suffix.casefold() != '.zip':
            target = target.with_suffix('.zip')
        count = archive_transcripts(course, target)
        return {'path': str(target), 'count': count}

    def window_action(self, action):
        if action == 'minimize':
            self.window.minimize()
        elif action == 'maximize':
            self.maximized = not self.maximized
            (self.window.maximize if self.maximized else self.window.restore)()
        elif action == 'close':
            self.window.destroy()
        return self.maximized

    def _disconnect(self):
        context = self.context
        with self.lock:
            self.context = self.browser = None
            self.browser_course = ''
        if context is not None:
            context.__exit__(None, None, None)

    def _closing(self):
        if self.busy:
            if self.busy == 'saving':
                self.stop()
            with self.lock:
                self.notice = '진행 중인 작업이 끝나면 창을 닫을 수 있습니다.'
            return False
        self._disconnect()
        if self.profile is not None:
            self.profile.cleanup()
        return True

    def _attach(self, window):
        self.window = window
        window.expose(self.snapshot, self.open_campus, self.scan, self.choose_folder, self.start,
                      self.set_format, self.set_language, self.set_keep_audio, self.import_files,
                      self.preview, self.export, self.retry, self.stop, self.open_result, self.window_action,
                      self.set_university, self.create_course, self.select_course, self.rename_course,
                      self.export_course, self.set_model, self.install_model, self.set_appearance)
        window.events.closing += self._closing


def main():
    import webview

    app = App(webview.FileDialog.FOLDER, webview.FileDialog.OPEN, webview.FileDialog.SAVE)
    directory = Path(__file__).parent
    html = (directory / 'ecampus_gui.html').read_text(encoding='utf-8')
    for filename, mime in (('spool-logo.png', 'image/png'), ('konkuk-logo.png', 'image/png'),
                           ('soongsil-logo.svg', 'image/svg+xml')):
        logo = b64encode((directory / filename).read_bytes()).decode('ascii')
        html = html.replace(f'src="{filename}"', f'src="data:{mime};base64,{logo}"')
    app._attach(webview.create_window(APP_NAME, html=html, width=1235, height=830,
                                     min_size=(710, 540), frameless=True, easy_drag=False,
                                     background_color='#202023'))
    webview.start(gui='edgechromium', icon=str(directory / 'spool-logo.ico'))


if __name__ == '__main__':
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        mutex = kernel.CreateMutexW(None, False, r'Local\LectureTranscriptsLibrary')
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        already_open = ctypes.get_last_error() == 183
        if already_open:
            ctypes.windll.user32.MessageBoxW(None, 'Spool 앱이 이미 열려 있습니다.', APP_NAME, 0x40)
        else:
            main()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), APP_NAME, 0x10)
