import base64
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit
from urllib.request import urlopen

from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException, create_connection


HOME_PAGE = 'https://ecampus.konkuk.ac.kr/'
COURSE_HOME = '/ilos/st/course/submain_form.acl'
LIST_PATH = '/ilos/st/course/online_list_form.acl'
PLAYER_FRAME = 'iframe[src*="/ilos/st/course/online_view.acl"]'
NO_CONSOLE = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
ROWS = r'''Array.from(document.querySelectorAll('#lecture_form .lecture-box'), row => {
    const button = row.querySelector('img.view[onclick^="viewGo("]');
    const week = button?.getAttribute('onclick').match(/^viewGo\('(\d+)'/)?.[1];
    return {id: row.id, week: Number(week), title: row.querySelector('ol li')?.innerText.trim()};
}).filter(row => row.id && row.week && row.title)'''


class BrowserDisconnected(RuntimeError):
    pass


def wait_for(check, message, seconds=25):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        result = check()
        if result:
            return result
        sleep(0.2)
    raise RuntimeError(message)


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')[:90].rstrip(' .')
    if re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name, re.I):
        return '_' + name
    return name or '강의'


def lesson_name(week, lesson, title):
    title = re.sub(r'^\d+\s*차시\s*', '', title).strip()
    prefix = f'{week:02}주차 {lesson:02}차시'
    if not title or re.fullmatch(rf'0*{week}\s*주차\s*0*{lesson}\s*차시', title):
        return prefix
    return f'{prefix} - {safe_name(title)}'


def is_playlist(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and parsed.hostname == 'lmsvod.konkuk.ac.kr'
            and parsed.path.endswith('.m3u8'))


def playlist_duration(body):
    if not body.startswith('#EXTM3U') or '#EXT-X-ENDLIST' not in body.splitlines():
        return 0
    for line in body.splitlines():
        if line.startswith(('#EXT-X-KEY:', '#EXT-X-SESSION-KEY:')) and 'METHOD=NONE' not in line:
            raise RuntimeError('암호화된 재생목록입니다.')
    return sum(float(value) for value in re.findall(r'^#EXTINF:([\d.]+),', body, re.M))


class Chrome:
    def __init__(self, port):
        self.port = port
        self.guide = ''
        self.socket = None
        page = wait_for(lambda: next(iter(self._pages()), None), 'Chrome 탭을 찾을 수 없습니다.')
        self._attach(page)

    def _pages(self):
        try:
            with urlopen(f'http://127.0.0.1:{self.port}/json/list', timeout=5) as response:
                return [page for page in json.load(response) if page['type'] == 'page']
        except OSError as error:
            raise BrowserDisconnected('e캠퍼스 Chrome 연결이 끊겼습니다.') from error

    def _attach(self, page):
        if self.socket is not None:
            self.socket.close()
        try:
            self.socket = create_connection(page['webSocketDebuggerUrl'], timeout=20, suppress_origin=True)
        except (OSError, WebSocketConnectionClosedException, WebSocketTimeoutException) as error:
            raise BrowserDisconnected('e캠퍼스 Chrome 탭 연결이 끊겼습니다.') from error
        self.message_id = 0
        self.playlists = {}
        self.command('Page.enable')
        self.command('Network.enable')
        self.command('Network.setCacheDisabled', cacheDisabled=True)
        if self.guide:
            self.install_guide(self.guide)

    def install_guide(self, source):
        self.guide = source
        self.command('Page.addScriptToEvaluateOnNewDocument', source=source)
        self.js(source)

    def select_course_tab(self, matches=None):
        matches = matches or course_path
        pages = [page for page in self._pages() if matches(page['url'])]
        if len(pages) == 1:
            self._attach(pages[0])
        elif len(pages) > 1:
            raise RuntimeError('Chrome에 과목 탭이 여러 개 열려 있습니다. 가져올 과목 탭만 열어 주세요.')

    def command(self, method, **params):
        try:
            return self._command(method, **params)
        except (OSError, WebSocketConnectionClosedException, WebSocketTimeoutException) as error:
            raise BrowserDisconnected('e캠퍼스 Chrome 연결이 끊겼습니다.') from error

    def _command(self, method, **params):
        self.message_id += 1
        self.socket.send(json.dumps({'id': self.message_id, 'method': method, 'params': params}))
        while True:
            message = json.loads(self.socket.recv())
            if message.get('method') in ('Inspector.detached', 'Inspector.targetCrashed'):
                raise BrowserDisconnected('e캠퍼스 Chrome 탭이 닫혔습니다.')
            if message.get('id') == self.message_id:
                if 'error' in message:
                    error = message['error']['message']
                    if error in ('No target with given id found', 'Target closed'):
                        raise BrowserDisconnected('e캠퍼스 Chrome 탭이 닫혔습니다.')
                    raise RuntimeError(error)
                return message.get('result', {})
            if message.get('method') == 'Network.responseReceived':
                event = message['params']
                response = event['response']
                if response['status'] in (200, 206) and is_playlist(response['url']):
                    self.playlists[event['requestId']] = response['url']

    def js(self, expression):
        result = self.command('Runtime.evaluate', expression=expression, returnByValue=True)
        if 'exceptionDetails' in result:
            raise RuntimeError('페이지가 바뀌는 동안 화면 요소를 읽지 못했습니다.')
        return result['result'].get('value')

    def click(self, selector, frame=False):
        point = self.js(f'''(() => {{
            const frame = {f'document.querySelector({json.dumps(PLAYER_FRAME)})' if frame else 'null'};
            const doc = frame?.contentDocument || document;
            const container = doc.querySelector({json.dumps(selector)});
            if (!container?.getClientRects().length) return null;
            const inner = container.matches('a, button, [onclick]') ? null :
                Array.from(container.querySelectorAll('a, button, [onclick]'))
                    .find(node => node.getClientRects().length);
            const element = inner || container;
            element.scrollIntoView({{block: 'center', inline: 'center'}});
            const box = element.getBoundingClientRect();
            const offset = frame?.getBoundingClientRect();
            return {{x: box.left + box.width / 2 + (offset?.left || 0),
                     y: box.top + box.height / 2 + (offset?.top || 0)}};
        }})()''')
        if not point:
            raise RuntimeError(f'화면에서 버튼을 찾지 못했습니다. {selector}')
        for event in ('mousePressed', 'mouseReleased'):
            self.command('Input.dispatchMouseEvent', type=event, button='left', clickCount=1, **point)

    def navigate(self, url):
        result = self.command('Page.navigate', url=url)
        if result.get('errorText'):
            raise RuntimeError('강의 목록을 여는 중 네트워크 오류가 발생했습니다.')

    def minimize(self, enabled):
        window = self.command('Browser.getWindowForTarget')
        bounds = window.get('bounds', {})
        current = bounds.get('windowState')
        if enabled and current != 'minimized':
            self.command('Browser.setWindowBounds', windowId=window['windowId'], bounds={'windowState': 'minimized'})
        elif not enabled:
            if current == 'minimized':
                self.command('Browser.setWindowBounds', windowId=window['windowId'], bounds={'windowState': 'normal'})
            self.command('Page.bringToFront')

    def rows_for(self, week):
        wait_for(lambda: self.js(f'Boolean(document.querySelector("#week-{week}"))'),
                 f'{week}주차 목록을 열지 못했습니다. 로그인 상태를 확인해 주세요.')
        rows = [row for row in self.js(ROWS) if row['week'] == week]
        if rows:
            return rows
        self.click(f'#week-{week}')
        return wait_for(lambda: [row for row in self.js(ROWS) if row['week'] == week],
                        f'{week}주차에 재생 가능한 강의가 없습니다.')

    def media_playlist(self):
        self.js('0')
        for request, url in list(self.playlists.items()):
            try:
                response = self.command('Network.getResponseBody', requestId=request)
            except BrowserDisconnected:
                raise
            except RuntimeError:
                continue
            body = response['body']
            if response.get('base64Encoded'):
                body = base64.b64decode(body).decode('utf-8-sig')
            duration = playlist_duration(body)
            if duration:
                return url, duration
        return None

    def get_audio(self, row, output, ffmpeg, ffprobe):
        self.playlists.clear()
        self.click(f'#{row["id"]} img.view')
        frame = f'document.querySelector({json.dumps(PLAYER_FRAME)})'
        wait_for(lambda: self.js(f'Boolean({frame}?.contentDocument?.querySelector("video"))'),
                 '이 차시의 동영상 재생 화면을 열지 못했습니다.')
        entries = self.js('document.querySelectorAll("#naviViewer ul li, #naviViewer ol li").length')
        if entries > 1:
            raise RuntimeError('한 차시에 영상이 여러 개입니다. 이 차시의 목차 확인이 필요합니다.')
        playlist = wait_for(
            lambda: self.media_playlist() or self.js(f'''Boolean({frame}?.contentDocument
                ?.querySelector('.vjs-big-play-button')?.getClientRects().length)'''),
            '동영상 재생 버튼이나 재생목록을 찾지 못했습니다.')
        if playlist is True:
            self.click('.vjs-big-play-button', frame=True)
            playlist = wait_for(self.media_playlist, '완결된 영상 재생목록을 찾지 못했습니다.')
        url, duration = playlist
        self.js(f'{frame}?.contentDocument?.querySelector("video")?.pause()')
        save_audio(ffmpeg, ffprobe, url, duration, output)


def save_audio(ffmpeg, ffprobe, url, duration, output, normalize=False):
    with TemporaryDirectory(prefix='.ecampus-', dir=output.parent) as directory:
        temporary = Path(directory) / 'audio.m4a'
        encoding = ['-c:a', 'aac', '-ar', '16000', '-ac', '1'] if normalize else ['-c:a', 'copy']
        process = subprocess.run([ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'warning',
                                  '-rw_timeout', '20000000', '-i', url,
                                  '-map', '0:a:0', *encoding, str(temporary)],
                                 capture_output=True, text=True, errors='replace', timeout=900,
                                 creationflags=NO_CONSOLE)
        missing_segment = re.search(r'Failed to open segment|Error when loading .*segment', process.stderr, re.I)
        if process.returncode or missing_segment:
            status = re.search(r'HTTP error (\d{3})', process.stderr)
            reason = f' 서버 응답 HTTP {status[1]}.' if status else ''
            raise RuntimeError(f'FFmpeg가 이 차시의 음성을 읽지 못했습니다.{reason}')
        probe = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration',
                                '-of', 'default=noprint_wrappers=1:nokey=1', str(temporary)],
                               capture_output=True, text=True, check=True, timeout=30,
                               creationflags=NO_CONSOLE)
        actual = float(probe.stdout.strip())
        if actual <= 0 or actual < duration - max(2, duration * 0.01):
            raise RuntimeError('저장된 음성이 비어 있거나 강의 길이보다 짧습니다.')
        temporary.rename(output)


def course_path(url):
    parsed = urlsplit(url)
    if parsed.scheme == 'https' and parsed.hostname == 'ecampus.konkuk.ac.kr':
        if parsed.path in (COURSE_HOME, LIST_PATH):
            return parsed.path
    return None


def course_info(browser):
    list_url = browser.js('location.href')
    if not course_path(list_url):
        browser.select_course_tab()
        list_url = browser.js('location.href')
    if course_path(list_url) == COURSE_HOME:
        first_week = browser.js(r'''Array.from(document.querySelectorAll('[id^="week-"]'))
            .find(node => /^week-\d+$/.test(node.id) && node.getClientRects().length)?.id''')
        prompt = '과목 홈에서 ‘1주’를 눌러 차시와 ‘학습하기’ 버튼이 보이는 화면을 열어 주세요.'
        if first_week:
            browser.click(f'#{first_week}')
        else:
            if not browser.js('Boolean(document.querySelector("#menu_lecture_weeks"))'):
                raise RuntimeError(prompt)
            browser.click('#menu_lecture_weeks')
        try:
            wait_for(lambda: course_path(browser.js('location.href')) == LIST_PATH, prompt, 8)
        except RuntimeError:
            if first_week and course_path(browser.js('location.href')) == COURSE_HOME and browser.js(
                    'Boolean(document.querySelector("#menu_lecture_weeks"))'):
                browser.click('#menu_lecture_weeks')
                wait_for(lambda: course_path(browser.js('location.href')) == LIST_PATH, prompt, 10)
            else:
                raise
        list_url = browser.js('location.href')
    if course_path(list_url) != LIST_PATH:
        raise RuntimeError('Chrome에서 전사할 과목을 열어 주세요. 과목 홈의 ‘1주’를 누르면 차시 목록이 열립니다.')
    wait_for(lambda: browser.js('Boolean(document.querySelector("#lecture_form .lecture-box"))'),
             '차시 목록이 아직 표시되지 않았습니다. Chrome에서 ‘1주’를 눌러 차시가 보이는지 확인해 주세요.', 12)
    course = browser.js('document.querySelector("#eclass_subject_change")?.innerText.trim()')
    weeks = browser.js(r'''Array.from(document.querySelectorAll('[id^="week-"]'),
        item => /^week-(\d+)$/.exec(item.id)?.[1]).filter(Boolean).map(Number)''')
    if not course or not weeks:
        raise RuntimeError('과목명과 주차 목록을 찾지 못했습니다.')
    return list_url, course, weeks


def course_folder(course):
    return Path.home() / 'Downloads' / 'eCampus' / safe_name(course)


def return_to_course(browser, list_url, first_week):
    if course_path(browser.js('location.href')) != LIST_PATH:
        browser.navigate(list_url)
        wait_for(lambda: browser.js(f'Boolean(document.querySelector("#week-{first_week}"))'),
                 '강의 목록에 돌아오지 못했습니다. 로그인 상태를 확인해 주세요.')


def run_course(browser, ffmpeg, ffprobe):
    input('열린 Chrome에서 로그인하고 해당 과목의 온라인강의 목록을 연 뒤, 여기서 Enter를 누르세요. ')
    list_url, course, weeks = course_info(browser)
    output = course_folder(course)
    output.mkdir(parents=True, exist_ok=True)
    print(f'{course} · {len(weeks)}개 주차 · 저장 위치: {output}', flush=True)
    failures = []
    saved = skipped = 0
    for week in weeks:
        try:
            rows = browser.rows_for(week)
        except RuntimeError as error:
            failures.append(f'{week:02}주차 — {error}')
            continue
        for position, row in enumerate(rows, 1):
            name = lesson_name(week, position, row['title'])
            destination = output / f'{name}.m4a'
            if destination.is_file():
                skipped += 1
                print(f'저장됨 · {name}', flush=True)
                continue
            print(f'처리 중 · {name}', flush=True)
            try:
                browser.get_audio(row, destination, ffmpeg, ffprobe)
                saved += 1
            except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                failures.append(f'{name} — {error}')
                print(f'실패 · {failures[-1]}', flush=True)
            finally:
                return_to_course(browser, list_url, weeks[0])
                if position < len(rows):
                    browser.rows_for(week)

    print(f'완료 · 새 파일 {saved}개 · 기존 파일 {skipped}개 · 실패 {len(failures)}건')
    for failure in failures:
        print(f'  {failure}')
    return 1 if failures else 0


def audio_tools():
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise RuntimeError('FFmpeg와 ffprobe가 PATH에 있어야 합니다.')
    return ffmpeg, ffprobe


@contextmanager
def open_browser(profile=None, page=HOME_PAGE):
    chrome = next((Path(os.environ[key]) / 'Google/Chrome/Application/chrome.exe'
                   for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA')
                   if os.environ.get(key) and
                   (Path(os.environ[key]) / 'Google/Chrome/Application/chrome.exe').is_file()), None)
    if chrome is None:
        raise RuntimeError('설치된 Google Chrome을 찾지 못했습니다.')
    with (nullcontext(profile) if profile else TemporaryDirectory(
            prefix='ecampus-chrome-', ignore_cleanup_errors=True)) as profile:
        active = Path(profile) / 'DevToolsActivePort'
        restart = active.is_file()
        active.unlink(missing_ok=True)
        process = subprocess.Popen([str(chrome), f'--user-data-dir={profile}',
                                    '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
                                    '--no-first-run', '--no-default-browser-check', '--mute-audio',
                                    '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
                                    *(['--restore-last-session'] if restart else []), 'about:blank'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        browser = None
        try:
            port = wait_for(lambda: next(iter(active.read_text().splitlines()), None) if active.is_file() else None,
                            '자동화용 Chrome을 시작하지 못했습니다.')
            browser = Chrome(port)
            browser.navigate(page)
            yield browser
        finally:
            if browser is not None:
                try:
                    browser.command('Browser.close')
                except Exception:
                    pass
                browser.socket.close()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=8)


def main():
    tools = audio_tools()
    with open_browser() as browser:
        return run_course(browser, *tools)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit('중단했습니다. 완료된 파일은 다음 실행에서 건너뜁니다.')
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error))
