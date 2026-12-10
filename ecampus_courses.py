import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from ecampus_transcript import FORMATS


SCHOOLS = {'konkuk': '건국대학교', 'soongsil': '숭실대학교'}


class CourseLibrary:
    def __init__(self, path=None):
        base = Path(os.environ.get('LOCALAPPDATA', Path.home()))
        self.path = Path(path) if path else base / 'LectureTranscripts' / 'courses.json'
        self.data = {'university': 'konkuk', 'active': {}, 'courses': []}
        if self.path.is_file():
            try:
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(saved['courses'], list) or not isinstance(saved['active'], dict):
                    raise ValueError('Invalid course library.')
                self.data.update(saved)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise RuntimeError(f'수업 보관함을 읽을 수 없습니다. {self.path}') from error

    @property
    def courses(self):
        return self.data['courses']

    def get(self, course_id):
        return next((course for course in self.courses if course['id'] == course_id), None)

    def add(self, name, school, folder, kind):
        course = {'id': uuid4().hex, 'name': name, 'school': school, 'kind': kind, 'folder': str(folder),
                  'source_name': '', 'list_url': '', 'weeks': [], 'items': [], 'extension': '.md',
                  'language': None, 'keep_audio': False}
        self.courses.append(course)
        return course

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='.courses-', dir=self.path.parent) as temporary:
            draft = Path(temporary) / self.path.name
            draft.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding='utf-8')
            draft.replace(self.path)


def item_folder(folder, item):
    week = item.get('week')
    return folder / f'{week:02d}주차' if item.get('lms') == 'soongsil' and isinstance(week, int) and week > 0 else folder


def available_formats(folder, item):
    directory = item_folder(folder, item)
    formats = (item['material'],) if item.get('material') else FORMATS
    return [extension for extension in formats if (directory / f'{item["stem"]}{extension}').is_file()]


def archive_course(course, target):
    folder = Path(course['folder'])
    files = list(dict.fromkeys(item_folder(folder, item) / f'{item["stem"]}{extension}' for item in course['items']
                               for extension in available_formats(folder, item)))
    if not files:
        raise RuntimeError('이 수업에 내보낼 파일이 아직 없습니다.')
    with TemporaryDirectory(prefix='.ecampus-zip-', dir=target.parent) as temporary:
        draft = Path(temporary) / target.name
        with ZipFile(draft, 'w', ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, arcname=path.relative_to(folder))
        try:
            draft.rename(target)
        except FileExistsError as error:
            raise RuntimeError('같은 이름의 ZIP이 있습니다. 다른 파일 이름으로 저장해 주세요.') from error
    return len(files)
