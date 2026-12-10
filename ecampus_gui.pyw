from base64 import b64encode
import ctypes
import json
import os
from pathlib import Path
from subprocess import SubprocessError
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from ecampus_audio import (HOME_PAGE, BrowserDisconnected, audio_tools, course_folder, course_info,
                           course_path, lesson_name, open_browser, return_to_course, safe_name)
from ecampus_courses import SCHOOLS, CourseLibrary, archive_course, available_formats, item_folder
from ecampus_delete import recycle_paths
import ecampus_soongsil as soongsil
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
        self.browser_school = ''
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
        lessons = [{'id': item['id'], 'name': item['stem'], 'ready': bool(item.get('outputs')),
                    'material': bool(item.get('material'))}
                   for item in course['items']]
        folder = Path(course['folder'])
        weeks = {item['week']: str(item_folder(folder, item)) for item in course['items']
                 if item.get('lms') == 'soongsil' and item_folder(folder, item) != folder}
        return {'id': course['id'], 'name': course['name'], 'lessons': lessons, 'folder': str(folder),
                'week_folders': sorted(weeks.items()),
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
        self._launch('opening', self._connect)

    def _connect(self):
        if self.browser is not None:
            try:
                if self.browser_school != self.university:
                    self.browser.navigate(soongsil.HOME_PAGE if self.university == 'soongsil' else HOME_PAGE)
                    self.browser_school = self.university
                self.browser.minimize(False)
                self.browser_course = ''
                return
            except BrowserDisconnected:
                self._disconnect()
        self._launch_browser()

    def _launch_browser(self, page=None):
        page = page or (soongsil.HOME_PAGE if self.university == 'soongsil' else HOME_PAGE)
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
            self.browser_school = self.university

    def _set_notice(self, notice):
        with self.lock:
            self.notice = notice

    def _restore_course(self):
        if self.university == 'soongsil':
            return self._restore_soongsil()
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

    def _restore_soongsil(self):
        saved = soongsil.course_path(self.list_url)
        if not saved:
            raise CourseUnavailable('숭실대 LMS의 주차학습 페이지를 열고 목록을 불러와 주세요.')
        if self.browser is None:
            self._launch_browser(self.list_url)
        else:
            self.browser.navigate(self.list_url)
        deadline = monotonic() + 150
        alerted = False
        while not self.stop_requested.is_set() and monotonic() < deadline:
            current = soongsil.course_path(self.browser.js('location.href'))
            if current and current[1] == saved[1] and self.browser.js(
                    'Boolean(document.querySelector("#tool_content")?.contentDocument?.querySelector("#root"))'):
                self.browser.minimize(True)
                self.browser_course = self.list_url
                self._set_notice('')
                return
            if not alerted and monotonic() > deadline - 145:
                self.browser.minimize(False)
                self._set_notice('Chrome에서 숭실대 통합 로그인 후 이 과목의 주차학습을 열어 주세요.')
                alerted = True
            self.stop_requested.wait(.5)
        raise CourseUnavailable('숭실대 주차학습으로 연결하지 못했습니다. 로그인 후 다시 시도해 주세요.')

    def _soongsil_item(self, item):
        for attempt in range(2):
            try:
                if self.browser is None or self.browser_course != self.list_url:
                    self._restore_soongsil()
                return soongsil.open_item(self.browser, item['url'], self.list_url)
            except BrowserDisconnected as error:
                self._disconnect()
                if attempt:
                    raise CourseUnavailable('Chrome 연결이 반복해서 끊겼습니다. 다시 시도해 주세요.') from error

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
                self._set_notice('Chrome을 다시 열었습니다. 로그인하고 과목의 주차별 목록을 불러와 주세요.')
                return
            self._restore_course()
            self._scan()

    def _scan(self):
        if self.browser is None:
            if not self.list_url:
                raise RuntimeError('e캠퍼스 브라우저를 먼저 열어 주세요.')
            self._restore_course()
        items, missing = [], []
        ssu = self.university == 'soongsil'
        if ssu:
            list_url, source_name, weeks, rows = soongsil.scan(self.browser, self.stop_requested.is_set)
            numbers = {}
            for row in rows:
                week = row['week']
                number = numbers[week] = numbers.get(week, 0) + 1
                items.append({'id': row['id'], 'week': week, 'number': number,
                              'stem': lesson_name(week, number, row['title']), 'url': row['url'],
                              'lms': 'soongsil', 'source': '', 'status': 'queued', 'message': ''})
        else:
            list_url, source_name, weeks = course_info(self.browser)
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
                           and (course['list_url'] == list_url if ssu else course['source_name'] == source_name)), None)
            if not course:
                manual = self.library.get(self.active_id)
                course = manual if manual and manual['kind'] == 'manual' else self._add_course(source_name, 'online')
            self._load_course(course)
            course['kind'] = 'online'
            self.source_name, self.list_url, self.weeks = source_name, list_url, weeks
            saved = {item['id']: item for item in self.items}
            occupied = {item['stem'].casefold() for item in self.items} if ssu else set()
            ordered = []
            for item in items:
                previous = saved.pop(item['id'], None)
                if previous:
                    if ssu:
                        previous['url'] = item['url']
                        if previous['status'] == 'skipped':
                            previous['status'], previous['message'] = 'queued', ''
                    item = previous
                elif ssu and item['stem'].casefold() in occupied:
                    item['stem'] += f' ({item["id"]})'
                occupied.add(item['stem'].casefold())
                ordered.append(item)
            self.items = ordered + list(saved.values())
            self._refresh_outputs(preserve_failures=True)
            self.scan_id += 1
            if missing:
                self.notice = '목록을 읽지 못한 주차: ' + ', '.join(f'{week}주차' for week in missing)
            self._commit()
        try:
            self.browser.minimize(True)
            self.browser_course = list_url if ssu else source_name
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
            if self.busy:
                return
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
                if self.busy:
                    return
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
            extension = item.get('material', self.extension)
            filename = f'{item["stem"]}{extension}'
            if item.get('lms') and not (item.get('material') or item.get('online')):
                filename = item['stem']
            keep_failure = preserve_failures and filename == item.get('file') and item['status'] == 'failed'
            item['file'] = filename
            item['outputs'] = available_formats(self.folder, item)
            if extension in item['outputs']:
                item['status'], item['message'] = 'completed', ''
            elif not keep_failure and item['status'] != 'skipped':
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
                self.notice = '현재 항목 처리가 끝나면 대기열을 중지합니다.'

    @staticmethod
    def _segments_path(course, item, model='base', language=None):
        model = item.get('segments_model', model)
        language = item.get('segments_language', language or course['language'])
        version = '' if model == 'base' else f'.{model}'
        directory = item_folder(Path(course['folder']) / '.ecampus-segments' / course['storage_key'], item)
        return (directory /
                f'{item["stem"]}{version}.{language or "auto"}.json')

    def _save(self, selected=None, retry=False):
        if self.folder is None or not self.items:
            raise RuntimeError('강의 목록이나 로컬 파일을 먼저 불러와 주세요.')
        tools = audio_tools() if self.university != 'soongsil' else None
        self.folder.mkdir(parents=True, exist_ok=True)
        course = self.library.get(self.active_id)
        cache = self.folder / '.ecampus-audio-cache' / self.storage_key
        transcriber = None
        missing_model = ''
        for item in self.items:
            if self.stop_requested.is_set():
                break
            if item['status'] != ('failed' if retry else 'queued'):
                continue
            if selected is not None and item['id'] not in selected:
                continue
            ssu = item.get('lms') == 'soongsil'
            directory = item_folder(self.folder, item)
            output = directory / f'{item["stem"]}{item.get("material", self.extension)}'
            if output.is_file():
                self._status(item, 'completed', '이미 저장된 파일이 있습니다.')
                continue
            try:
                resource = None
                if ssu and (item.get('material') or not item.get('online')):
                    self._status(item, 'running', '숭실대 학습 항목 확인 중')
                    resource = self._soongsil_item(item)
                    suffix, url, _, frame = resource
                    if suffix:
                        if suffix not in soongsil.DOCUMENTS:
                            raise soongsil.UnsupportedItem('지원되는 PDF 또는 PowerPoint 파일이 아닙니다.')
                        directory.mkdir(parents=True, exist_ok=True)
                        output = directory / f'{item["stem"]}{suffix}'
                        item['material'], item['file'] = suffix, output.name
                        self._status(item, 'running', '강의 자료 원본 받는 중')
                        if not output.is_file():
                            soongsil.save_document(self.browser, url, frame, output)
                        self._status(item, 'completed')
                        continue
                    item.pop('material', None)
                    item['online'] = True
                    output = directory / f'{item["stem"]}{self.extension}'
                    item['file'] = output.name
                directory.mkdir(parents=True, exist_ok=True)
                metadata = self._segments_path(course, item)
                segments = json.loads(metadata.read_text(encoding='utf-8')) if metadata.is_file() else None
                if segments is None and not installed_model(self.model):
                    raise ModelRequired(f'전사를 시작하려면 Whisper {self.model} 모델을 설치해 주세요.')
                cached_audio = item_folder(cache, item) / f'{item["stem"]}.m4a'
                audio = Path(item['source']) if item['source'] else output.with_suffix('.m4a')
                if segments is None or (self.keep_audio and not item['source'] and not audio.is_file()):
                    if not audio.is_file() and not item['source']:
                        audio = cached_audio
                        if not audio.is_file():
                            self._status(item, 'running', '강의 음성 가져오는 중')
                            audio.parent.mkdir(parents=True, exist_ok=True)
                            tools = tools or audio_tools()
                            if ssu:
                                _, _, media, frame = resource or self._soongsil_item(item)
                                if not media:
                                    item['online'] = False
                                    raise RuntimeError('학습 항목의 형식이 바뀌었습니다. 다시 시도해 주세요.')
                                soongsil.collect_audio(self.browser, media, frame, audio, *tools)
                            else:
                                self._collect_audio(item, audio, *tools)
                    if segments is None:
                        self._status(item, 'running', '로컬 Whisper로 전사 중')
                        if transcriber is None:
                            tools = tools or audio_tools()
                            transcriber = LocalWhisper(tools[0], self.model)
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
                        if audio.parent != cache:
                            audio.parent.rmdir()
                        cache.rmdir()
                        cache.parent.rmdir()
                    except OSError:
                        pass
            except ModelRequired as error:
                if ssu:
                    self._status(item, 'failed', str(error))
                    missing_model = str(error)
                    continue
                self._status(item, 'failed' if retry else 'queued', str(error))
                raise
            except CourseUnavailable as error:
                self._status(item, 'failed' if retry else 'queued', str(error))
                raise
            except soongsil.UnsupportedItem as error:
                self._status(item, 'skipped', str(error))
            except BrowserDisconnected as error:
                self._disconnect()
                self._status(item, 'failed', str(error))
            except (OSError, RuntimeError, ValueError, SubprocessError) as error:
                self._status(item, 'failed', str(error))
            except Exception:
                self._status(item, 'failed', '이 차시의 전사를 계속할 수 없습니다.')
                raise
        if self.stop_requested.is_set():
            with self.lock:
                self.notice = '대기열이 중지되었습니다.'
        elif missing_model:
            with self.lock:
                self.model_issue = self.notice = missing_model

    def _status(self, item, status, message=''):
        with self.lock:
            item['status'], item['message'] = status, message
            if status in ('completed', 'failed', 'queued', 'skipped'):
                item['outputs'] = available_formats(self.folder, item)
                self._commit()

    def open_result(self, item_id=None, course_id=None, folder_only=False):
        path = self.folder
        if item_id is not None:
            _, _, result = self._result(item_id, course_id)
            if result is None:
                return
            path = result.parent if folder_only else result
        if path is not None and path.exists():
            os.startfile(path)

    @staticmethod
    def _item_files(course, item, folder):
        stem = item['stem']
        storage_key = course.get('storage_key', safe_name(course['name']))
        destination = item_folder(folder, item)
        paths = [destination / f'{stem}{extension}' for extension in available_formats(folder, item)]
        if not item['source'] and not item.get('material'):
            cache = item_folder(folder / '.ecampus-audio-cache' / storage_key, item)
            paths.extend((destination / f'{stem}.m4a', cache / f'{stem}.m4a'))
        segments = item_folder(folder / '.ecampus-segments' / storage_key, item)
        for model in MODELS:
            version = '' if model == 'base' else f'.{model}'
            paths.extend(segments / f'{stem}{version}.{language}.json'
                         for language in ('auto', 'ko', 'en', 'ja', 'zh'))
        return [path for path in paths if path.is_file()]

    def _delete_plan(self, course, item_ids, week):
        folder = Path(course['folder']).absolute()
        others = [Path(other['folder']).resolve() for other in self.library.courses if other is not course]
        originals = {Path(item['source']).resolve() for other in self.library.courses
                     for item in other['items'] if item['source']}
        if item_ids is None:
            items = [item for item in course['items'] if week is None or
                     (item.get('lms') == 'soongsil' and item['week'] == week)]
            if week is not None and not items:
                raise RuntimeError('삭제할 주차 폴더를 찾지 못했습니다.')
            target = item_folder(folder, items[0]) if week is not None else folder
            home = Path.home()
            protected = [home / name for name in ('Desktop', 'Documents', 'Downloads', 'Pictures', 'Videos', 'Music')]
            protected.extend((home, Path.cwd(), self.library.path.parent))
            protected.extend(Path(os.environ[name]) for name in ('OneDrive', 'SystemRoot', 'ProgramFiles')
                             if os.environ.get(name))
            if (target != target.resolve() or target == Path(target.anchor)
                    or any(path.resolve().is_relative_to(target) for path in protected)
                    or (target / '.git').exists()):
                raise RuntimeError('이 위치는 폴더 전체를 삭제할 수 없습니다. 필요한 항목만 선택해 주세요.')
            if any(other.is_relative_to(target) or target.is_relative_to(other) for other in others):
                raise RuntimeError('다른 수업의 저장 위치와 겹치는 폴더입니다.')
            if any(path.is_relative_to(target) for path in originals):
                raise RuntimeError('폴더에 불러온 로컬 원본이 있습니다. 필요한 항목만 선택해 주세요.')
        else:
            if not isinstance(item_ids, list) or not item_ids or not all(isinstance(item_id, str) for item_id in item_ids):
                raise RuntimeError('삭제할 항목을 선택해 주세요.')
            selected = set(item_ids)
            items = [item for item in course['items'] if item['id'] in selected]
            if len(items) != len(selected):
                raise RuntimeError('대기열이 변경되었습니다. 삭제할 항목을 다시 선택해 주세요.')
            other_items = {(item_folder(folder, item), item['stem'].casefold()) for item in course['items']
                           if item['id'] not in selected}
            if any((item_folder(folder, item), item['stem'].casefold()) in other_items for item in items):
                raise RuntimeError('선택하지 않은 항목과 저장 파일 이름이 겹칩니다.')
            target = None

        files = {}
        if target is None or week is not None:
            for item in items:
                outputs = self._item_files(course, item, folder)
                files[item['id']] = set()
                for path in outputs:
                    resolved = path.resolve()
                    if resolved in originals or (target is not None and resolved.is_relative_to(target)):
                        continue
                    if path != resolved or not resolved.is_relative_to(folder) or any(
                            resolved.is_relative_to(other) for other in others):
                        raise RuntimeError('저장 위치가 다른 폴더와 겹치는 항목은 삭제할 수 없습니다.')
                    files[item['id']].add(resolved)
        return target, [item['id'] for item in items], files

    def delete_results(self, course_id, expected_folder, item_ids=None, week=None):
        with self.lock:
            course = self.library.get(course_id)
            if self.busy or not course or course['school'] != self.university or course['folder'] != expected_folder:
                raise RuntimeError('수업 또는 저장 위치가 바뀌었습니다. 다시 확인해 주세요.')
            if week is not None and (type(week) is not int or week < 1 or item_ids is not None):
                raise RuntimeError('올바른 주차 폴더를 선택해 주세요.')
            target, selected, files = self._delete_plan(course, item_ids, week)
            self.busy, self.notice = 'deleting', ''
        warning = ''
        try:
            paths = sorted({path for outputs in files.values() for path in outputs})
            recycle_paths([target, *paths] if target is not None else paths)
        except (OSError, RuntimeError) as error:
            warning = str(error)
        finally:
            with self.lock:
                try:
                    folder_removed = target is not None and not target.exists()
                    if folder_removed and week is None:
                        self.library.courses.remove(course)
                        if course_id == self.active_id:
                            self._load_course(None)
                        completed = len(selected)
                    else:
                        removed = {item_id for item_id in selected if (target is None or folder_removed)
                                   and not any(path.exists() for path in files.get(item_id, ()))}
                        course['items'] = [item for item in course['items'] if item['id'] not in removed]
                        completed = len(removed)
                        if course_id == self.active_id:
                            self.items = [item for item in self.items if item['id'] not in removed]
                            self._refresh_outputs(preserve_failures=True)
                        else:
                            folder = Path(course['folder'])
                            for item in course['items']:
                                item['outputs'] = available_formats(folder, item)
                    self._commit()
                finally:
                    self.busy = ''
        return {'items': completed, 'folder_removed': folder_removed, 'warning': warning}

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
        path = item_folder(folder, item) / f'{item["stem"]}{extension}' if extension else None
        return course, item, path

    def preview(self, item_id, course_id=None):
        with self.lock:
            course, item, path = self._result(item_id, course_id)
            if path is None or item.get('material'):
                return None
            return {'title': path.name, 'text': path.read_text(encoding='utf-8-sig'),
                    'can_export': self._segments_path(course, item).is_file(), 'filename': path.name}

    def export(self, item_id, extension, course_id=None):
        if extension not in FORMATS:
            raise ValueError('지원하지 않는 파일 형식입니다.')
        with self.lock:
            course, item, path = self._result(item_id, course_id)
            if path is None or item.get('material'):
                return None
            metadata = self._segments_path(course, item)
            if not metadata.is_file():
                raise RuntimeError('이 전사에는 다른 형식으로 저장할 구간 정보가 없습니다.')
            output = item_folder(Path(course['folder']), item) / f'{item["stem"]}{extension}'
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
                raise RuntimeError('이 수업에 내보낼 파일이 아직 없습니다.')
        label = '강의 자료와 전사문' if course['school'] == 'soongsil' else '전사문'
        paths = self.window.create_file_dialog(self.save_dialog, directory=str(folder),
                                               save_filename=f'{safe_name(course["name"])} {label}.zip',
                                               file_types=('ZIP 파일 (*.zip)',))
        if not paths:
            return None
        target = Path(paths[0])
        if target.suffix.casefold() != '.zip':
            target = target.with_suffix('.zip')
        count = archive_course(course, target)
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
            self.browser_school = ''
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
                      self.export_course, self.delete_results, self.set_model, self.install_model, self.set_appearance)
        window.events.closing += self._closing


def main(ready=None):
    import webview

    app = App(webview.FileDialog.FOLDER, webview.FileDialog.OPEN, webview.FileDialog.SAVE)
    directory = Path(__file__).parent
    html = (directory / 'ecampus_gui.html').read_text(encoding='utf-8')
    for filename, mime in (('spool-logo.png', 'image/png'), ('konkuk-logo.png', 'image/png'),
                           ('soongsil-logo.svg', 'image/svg+xml')):
        logo = b64encode((directory / filename).read_bytes()).decode('ascii')
        html = html.replace(f'src="{filename}"', f'src="data:{mime};base64,{logo}"')
    window = webview.create_window(APP_NAME, html=html, width=1235, height=830, min_size=(710, 540),
                                   frameless=True, easy_drag=False, background_color='#202023')
    app._attach(window)
    if ready is not None:
        window.events.loaded += lambda: ready.touch()
    webview.start(gui='edgechromium', icon=str(directory / 'spool-logo.ico'))


if __name__ == '__main__':
    ready = Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == '--launcher-ready' else None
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
            main(ready)
    except Exception as error:
        if ready is not None:
            raise
        ctypes.windll.user32.MessageBoxW(None, str(error), APP_NAME, 0x10)
