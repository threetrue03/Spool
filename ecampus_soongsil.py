from contextlib import contextmanager
import base64
from io import BytesIO
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile, is_zipfile

from ecampus_audio import BrowserDisconnected, NO_CONSOLE, save_audio, wait_for


HOME_PAGE = 'https://lms.ssu.ac.kr/'
CANVAS = 'canvas.ssu.ac.kr'
COMMONS = 'commons.ssu.ac.kr'
MEDIA_HOSTS = {COMMONS, 'ssu-toast.commonscdn.com', 'ssuin-object.commonscdn.com'}
DOCUMENTS = ('.pdf', '.ppt', '.pptx')
VIDEO = ('.mp4', '.m4v', '.m4a', '.webm', '.m3u8')
WEEKLY_PATH = re.compile(r'/courses/(\d+)/external_tools/71/?')
ITEM_PATH = re.compile(r'/courses/(\d+)/modules/items/(\d+)/?')
EMBED_PATH = re.compile(r'/em/([0-9a-fA-F]+)/?')


class UnsupportedItem(RuntimeError):
    pass


def course_path(url):
    page = urlsplit(url)
    return WEEKLY_PATH.fullmatch(page.path) if same_host(page, CANVAS) else None


def same_host(parsed, host):
    return parsed.scheme == 'https' and parsed.netloc.lower() == host


# The weekly tool is a same-origin Canvas iframe. Some versions only render the visible weeks.
WEEKLY_SCRIPT = r"""(() => {
    const doc = document.querySelector('#tool_content')?.contentDocument;
    if (!doc?.querySelector('#root')) return null;
    const labels = /^(\d{1,2})\s*주차$/;
    const clean = text => text.replace(/\p{Co}/gu, '').trim();
    const nodes = [...doc.querySelectorAll('#root :is(button, [role="button"], summary, a[href])')];
    const expand = nodes.find(node => clean(node.textContent) === '모두 펼치기');
    if (expand) { expand.click(); return null; }
    const headings = nodes.filter(node => labels.test(clean(node.textContent)));
    if (!headings.length) return null;
    const rows = [];
    const weeks = [];
    let week;
    for (const node of nodes) {
        const heading = labels.exec(clean(node.textContent));
        if (heading) {
            week = Number(heading[1]);
            weeks.push(week);
        } else if (week && node.matches('a[href*="/modules/items/"]')) {
            rows.push({week, url: node.href, title: clean(node.textContent)});
        }
    }
    let scroller = headings[0].parentElement;
    while (scroller && !(scroller.scrollHeight > scroller.clientHeight + 2 &&
           /auto|scroll/.test(doc.defaultView.getComputedStyle(scroller).overflowY))) {
        scroller = scroller.parentElement;
    }
    scroller ||= doc.scrollingElement;
    if (MODE === 'top') scroller.scrollTop = 0;
    const more = scroller.scrollTop + scroller.clientHeight + 2 < scroller.scrollHeight;
    if (MODE === 'next' && more) scroller.scrollTop += Math.max(1, Math.floor(scroller.clientHeight * .7));
    const course = [...document.querySelectorAll('#breadcrumbs a')].find(link => /^\/courses\/\d+\/?$/.test(link.pathname));
    return {title: course?.textContent.trim(), weeks, rows, more};
})()"""


def scan(browser, stopped):
    match = course_path(browser.js('location.href'))
    if not match:
        browser.select_course_tab(course_path)
        match = course_path(browser.js('location.href'))
    if not match:
        raise RuntimeError('Chrome에서 통합 로그인 후 마이페이지 → 과목 홈 → 주차학습으로 이동해 주세요.')
    course_id = match[1]
    list_url = f'https://{CANVAS}/courses/{course_id}/external_tools/71'
    initial = wait_for(lambda: browser.js(WEEKLY_SCRIPT.replace('MODE', "'top'")),
                       '숭실대 주차학습 목록을 읽지 못했습니다. 로그인과 주차학습 탭을 확인해 주세요.')
    rows, weeks = {}, set()
    for _ in range(240):
        if stopped():
            raise RuntimeError('목록 읽기를 중지했습니다.')
        page = wait_for(lambda: browser.js(WEEKLY_SCRIPT.replace('MODE', "'next'")),
                        '주차학습 목록이 바뀌었습니다. 다시 불러와 주세요.', 5)
        weeks.update(page['weeks'])
        for row in page['rows']:
            link = urlsplit(row['url'])
            item = ITEM_PATH.fullmatch(link.path)
            if item and item[1] == course_id and same_host(link, CANVAS) and row['title']:
                rows.setdefault(item[2], {**row, 'id': item[2],
                                          'url': f'https://{CANVAS}{link.path}?return_url={urlsplit(list_url).path}'})
        if not page['more']:
            break
        sleep(.12)
    else:
        raise RuntimeError('주차학습 목록의 끝을 확인하지 못했습니다.')
    if not rows:
        raise RuntimeError('주차학습에 열 수 있는 항목이 없습니다.')
    return list_url, initial['title'] or f'숭실대 과목 {course_id}', sorted(weeks), list(rows.values())


def frame_id(browser, host, path=''):
    def walk(tree):
        frame = tree['frame']
        url = urlsplit(frame['url'])
        if same_host(url, host) and (not path or url.path == path):
            return frame['id']
        return next((found for child in tree.get('childFrames', []) if (found := walk(child))), None)

    tree = browser.command('Page.getFrameTree')['frameTree']
    return walk(tree) or tree['frame']['id']


@contextmanager
def resource_stream(browser, url, frame):
    link = urlsplit(url)
    if not same_host(link, link.hostname) or link.hostname not in MEDIA_HOSTS | {CANVAS}:
        raise RuntimeError('지원되는 숭실대 콘텐츠 주소가 아닙니다.')
    resource = browser.command('Network.loadNetworkResource', frameId=frame, url=url,
                               options={'disableCache': False, 'includeCredentials': True})['resource']
    handle = resource.get('stream')
    try:
        if resource.get('httpStatusCode') != 200 or not resource.get('success') or not handle:
            raise RuntimeError('LMS에서 원본을 받지 못했습니다. 로그인과 자료 열람 권한을 확인해 주세요.')

        def chunks():
            while True:
                reply = browser.command('IO.read', handle=handle, size=256 * 1024)
                data = reply['data']
                if data:
                    yield base64.b64decode(data) if reply.get('base64Encoded') else data.encode('utf-8')
                if reply.get('eof'):
                    break

        yield chunks()
    finally:
        if handle:
            browser.command('IO.close', handle=handle)


def extension(url):
    parts = urlsplit(url)
    path = parse_qs(parts.query).get('file_subpath', [parts.path])[0]
    return Path(unquote(path).replace('\\', '/')).suffix.lower()


def read_manifest(xml, viewer_url):
    viewer = urlsplit(viewer_url)
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as error:
        raise RuntimeError('Commons에서 콘텐츠 정보를 받지 못했습니다.') from error
    info = root.find('content_playing_info')
    embed = EMBED_PATH.fullmatch(viewer.path)
    if info is None or not embed or info.findtext('content_id') != embed[1]:
        raise RuntimeError('Commons 콘텐츠 정보가 열린 학습 항목과 일치하지 않습니다.')
    download = urljoin(viewer_url, info.findtext('content_download_uri', '').strip())
    suffix = extension(download)
    if suffix in DOCUMENTS:
        return suffix, download, []
    original = urljoin(viewer_url, info.findtext('content_uri', '').strip())
    if extension(original) in DOCUMENTS and original != viewer_url:
        return extension(original), original, []

    media = []
    uri = next((node.text for node in root.findall('service_root/media/media_uri')
                if node.get('method') == 'progressive' and node.get('target') == 'all' and node.text), '')
    if uri:
        for story in info.findall('story_list/story'):
            tracks = story.find('main_media_list')
            if tracks is None:
                continue
            choices = tracks.findall('main_media')
            track = next((node for node in choices if node.get('media_id') == tracks.get('default_media_id')),
                         next(iter(choices), None))
            if track is not None and track.text:
                name = track.text.strip()
                source = urljoin(viewer_url, name if urlsplit(name).scheme else uri.replace('[MEDIA_FILE]', quote(name)))
                if extension(source) in VIDEO:
                    media.append((source, float(story.findtext('story_duration') or 0)))
    if not media:
        # Commons video1 exposes its progressive source directly, without a story list.
        progressive = [node.findtext('media_uri', '') for node in info.findall('main_media/*/html5')
                       if node.findtext('method', '').strip() == 'progressive']
        candidates = progressive + [info.findtext(key, '') for key in
                                    ('content_uri', 'content_download_uri', 'media_uri')]
        for url in candidates:
            source = urljoin(viewer_url, url.strip())
            if extension(source) in VIDEO:
                media.append((source, float(info.findtext('content_duration') or 0)))
                break
    if not media:
        raise UnsupportedItem('저장할 PDF·PPT 원본 또는 지원되는 온라인강의가 없습니다.')
    if any(not same_host(urlsplit(url), urlsplit(url).hostname) or urlsplit(url).hostname not in MEDIA_HOSTS
           for url, _ in media):
        raise UnsupportedItem('지원되는 숭실대 영상 주소가 아닙니다.')
    return '', '', media


ITEM_SCRIPT = r"""(() => {
    const doc = document.querySelector('#tool_content')?.contentDocument;
    const frames = [...(doc?.querySelectorAll('iframe[src]') || [])];
    const viewer = frames.find(frame => frame.src.startsWith('https://commons.ssu.ac.kr/em/'));
    if (viewer) return {viewer: viewer.src};
    const root = doc?.querySelector('#root') || document.querySelector('main, #content');
    for (const link of root?.querySelectorAll('a[href]') || []) {
        const known = [link.getAttribute('download'), link.textContent.trim(), document.title]
            .find(label => /\.(pdf|pptx?)\s*$/i.test(label || ''));
        if (/\.(pdf|pptx?)(?:$|[?#])/i.test(link.href) ||
            (known && /\/files\/\d+\/download(?:$|[?#])/.test(link.href))) {
            return {file: link.href, title: known || ''};
        }
    }
    return null;
})()"""


def open_item(browser, url, list_url):
    link, course = urlsplit(url), course_path(list_url)
    match = ITEM_PATH.fullmatch(link.path)
    if not course or not match or match[1] != course[1] or not same_host(link, CANVAS):
        raise RuntimeError('이 과목의 주차학습 항목 주소가 아닙니다.')
    browser.navigate(url)

    def loaded():
        current = urlsplit(browser.js('location.href'))
        if same_host(current, CANVAS) and (current.path == link.path or
                                          current.path.startswith(f'/courses/{course[1]}/files/')):
            return browser.js(ITEM_SCRIPT)
        return None

    try:
        item = wait_for(loaded, '이 학습 항목의 원본이나 영상 뷰어를 찾지 못했습니다.', 12)
    except BrowserDisconnected:
        raise
    except RuntimeError as error:
        current = urlsplit(browser.js('location.href'))
        if not same_host(current, CANVAS) or '/login' in current.path:
            raise RuntimeError('숭실대 LMS에 다시 로그인하고 이 항목을 다시 시도해 주세요.') from error
        if re.match(rf'/courses/{course[1]}/(?:assignments|quizzes|discussion_topics)(?:/|$)', current.path):
            raise UnsupportedItem('과제·퀴즈·토론은 강의 자료 저장 대상에서 제외합니다.') from error
        raise

    if 'file' in item:
        suffix = extension(item['file'])
        return (suffix if suffix in DOCUMENTS else extension(item['title']), item['file'], [], frame_id(browser, CANVAS))
    viewer_url = item['viewer']
    viewer = urlsplit(viewer_url)
    embed = EMBED_PATH.fullmatch(viewer.path)
    if not embed or not same_host(viewer, COMMONS):
        raise UnsupportedItem('지원되는 Commons 뷰어가 아닙니다.')
    frame = frame_id(browser, COMMONS, viewer.path)
    manifest = f'https://{COMMONS}/viewer/ssplayer/uniplayer_support/content.php?content_id={embed[1]}'
    with resource_stream(browser, manifest, frame) as stream:
        data = BytesIO()
        for chunk in stream:
            data.write(chunk)
            if data.tell() > 1024 * 1024:
                raise RuntimeError('Commons 콘텐츠 정보가 너무 큽니다.')
    suffix, document, media = read_manifest(data.getvalue(), viewer_url)
    return suffix, document, media, frame


def save_document(browser, url, frame, output):
    with TemporaryDirectory(prefix='.spool-material-', dir=output.parent) as directory:
        draft = Path(directory) / output.name
        with resource_stream(browser, url, frame) as stream, draft.open('wb') as target:
            for chunk in stream:
                target.write(chunk)
        with draft.open('rb') as target:
            head = target.read(8)
        if output.suffix == '.pdf':
            valid = head.startswith(b'%PDF-')
        elif output.suffix == '.ppt':
            valid = head == bytes.fromhex('D0CF11E0A1B11AE1')
        else:
            valid = False
            if output.suffix == '.pptx' and is_zipfile(draft):
                with ZipFile(draft) as archive:
                    valid = 'ppt/presentation.xml' in archive.namelist()
        if not valid:
            raise RuntimeError('받은 파일이 요청한 PDF 또는 PowerPoint 원본과 일치하지 않습니다.')
        try:
            draft.rename(output)
        except FileExistsError:
            if not output.is_file():
                raise


def collect_audio(browser, media, frame, output, ffmpeg, ffprobe):
    with TemporaryDirectory(prefix='.spool-audio-', dir=output.parent) as directory:
        folder = Path(directory)
        parts = []
        for number, (url, duration) in enumerate(media):
            part = folder / f'{number}.m4a'
            try:
                save_audio(ffmpeg, ffprobe, url, duration, part, normalize=len(media) > 1)
            except (RuntimeError, subprocess.SubprocessError):
                if extension(url) == '.m3u8':
                    raise
                source = folder / f'{number}{extension(url)}'
                with resource_stream(browser, url, frame) as stream, source.open('wb') as target:
                    for chunk in stream:
                        target.write(chunk)
                save_audio(ffmpeg, ffprobe, str(source), duration, part, normalize=len(media) > 1)
                source.unlink()
            parts.append(part)
        if len(parts) == 1:
            parts[0].rename(output)
            return
        listing = folder / 'parts.txt'
        listing.write_text(''.join(f'file {part.name}\n' for part in parts), encoding='ascii')
        joined = folder / 'joined.m4a'
        result = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'concat', '-i', str(listing),
                                 '-c:a', 'copy', str(joined)], capture_output=True, timeout=900,
                                creationflags=NO_CONSOLE)
        if result.returncode:
            raise RuntimeError('강의 영상의 여러 구간을 합치지 못했습니다.')
        shutil.move(joined, output)
