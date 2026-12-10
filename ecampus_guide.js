(() => {
  if (window.top !== window || location.hostname !== 'ecampus.konkuk.ac.kr' ||
      location.pathname.includes('/online_view') || sessionStorage.getItem('ecampus-guide-dismissed')) return;

  function mount() {
    if (document.getElementById('ecampus-transcript-guide')) return;
    const host = document.createElement('div');
    host.id = 'ecampus-transcript-guide';
    const shadow = host.attachShadow({mode: 'open'});
    shadow.innerHTML = `
      <style>
        :host { position: fixed; inset: 0; z-index: 2147483646; pointer-events: none; }
        .tip { position: absolute; right: 18px; bottom: 18px; box-sizing: border-box; width: min(370px, calc(100vw - 36px));
          padding: 16px 42px 16px 17px; color: #142237; background: #fbfdff; border: 1px solid #b4c9dc;
          border-radius: 10px; box-shadow: 0 8px 24px #0c1b3426; pointer-events: auto;
          font: 14px/1.55 Pretendard, 'Noto Sans KR', 'Malgun Gothic', sans-serif; }
        .step { color: #245d96; font-size: 12px; margin: 0 0 4px; font-weight: 650; }
        strong { font-size: 16px; } p { margin: 5px 0 0; }
        button { position: absolute; top: 8px; right: 8px; width: 27px; height: 27px; border: 0;
          background: transparent; color: inherit; border-radius: 4px; font: 19px/1 system-ui; cursor: pointer; }
        button:hover, button:focus-visible { background: #e3edf9; }
        .focus { position: absolute; border: 2px solid #1475c9; border-radius: 6px; box-sizing: border-box;
          animation: pulse 1.8s cubic-bezier(.2,.65,.4,1) 2; }
        @keyframes pulse { 0% { box-shadow: 0 0 0 0 #1475c966; } 100% { box-shadow: 0 0 0 12px #1475c900; } }
        @media (prefers-reduced-motion: reduce) { .focus { animation: none; } }
      </style>
      <div class="focus" aria-hidden="true" hidden></div>
      <aside class="tip" aria-label="Spool 안내" aria-live="polite"><p class="step"></p><strong></strong><p class="hint"></p>
      <button type="button" aria-label="안내 닫기">×</button></aside>`;
    document.body.append(host);

    const focus = shadow.querySelector('.focus');
    let previousTitle = '';
    let scheduled = false;

    function visible(element) {
      if (!element) return false;
      const box = element.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight &&
        getComputedStyle(element).visibility !== 'hidden';
    }

    function buttonNamed(name) {
      return [...document.querySelectorAll('a, button, input[type=submit], input[type=button]')]
        .find(element => (element.innerText || element.value || '').trim() === name && visible(element));
    }

    function update() {
      scheduled = false;
      const onList = location.pathname === '/ilos/st/course/online_list_form.acl';
      const ready = onList && Boolean(document.querySelector('#lecture_form .lecture-box'));
      const firstWeek = [...document.querySelectorAll('[id^="week-"]')].find(element =>
        /^week-\d+$/.test(element.id) && visible(element));
      const lectureMenu = document.getElementById('menu_lecture_weeks');
      const login = buttonNamed('로그인');
      let stage, title, hint, target;
      if (ready) {
        stage = 4;
        title = '차시 목록을 열었어요';
        hint = '차시 제목과 ‘학습하기’ 버튼이 보이면, 앱으로 돌아가 ‘강의 목록 불러오기’를 누르세요.';
      } else if (firstWeek) {
        stage = 3;
        const week = firstWeek.id.slice(5);
        title = `작은 ‘${week}주’ 버튼을 눌러 주세요`;
        hint = '주차 버튼을 누르면 차시 제목과 ‘학습하기’가 표시됩니다. 과목 홈에서 앱의 ‘강의 목록 불러오기’를 눌러도 목록으로 이동합니다.';
        target = firstWeek;
      } else if (visible(lectureMenu)) {
        stage = 3;
        title = '온라인강의를 여세요';
        hint = '왼쪽 메뉴에서 온라인강의를 누르고, 차시와 ‘학습하기’ 버튼이 표시되는 화면을 열어 주세요.';
        target = lectureMenu;
      } else if (login || [...document.querySelectorAll('input[type=password]')].some(visible)) {
        stage = 1;
        title = 'e캠퍼스에 로그인하세요';
        hint = '로그인 후 전사할 과목으로 이동하세요.';
        target = login;
      } else {
        stage = 2;
        title = '전사할 과목을 여세요';
        hint = '수강과목에서 원하는 과목의 강의실을 선택하세요.';
        target = buttonNamed('수강과목');
      }
      if (previousTitle !== title) {
        shadow.querySelector('.step').textContent = `Spool · ${stage}/4단계`;
        shadow.querySelector('strong').textContent = title;
        shadow.querySelector('.hint').textContent = hint;
        previousTitle = title;
      }
      focus.hidden = !visible(target);
      if (!focus.hidden) {
        const box = target.getBoundingClientRect();
        Object.assign(focus.style, {left: `${box.left - 4}px`, top: `${box.top - 4}px`,
                                    width: `${box.width + 8}px`, height: `${box.height + 8}px`});
      }
    }

    function schedule() {
      if (!scheduled) {
        scheduled = true;
        requestAnimationFrame(update);
      }
    }

    const observer = new MutationObserver(schedule);
    observer.observe(document.body, {childList: true, subtree: true});
    window.addEventListener('scroll', schedule, true);
    window.addEventListener('resize', schedule);
    shadow.querySelector('button').addEventListener('click', () => {
      sessionStorage.setItem('ecampus-guide-dismissed', '1');
      observer.disconnect();
      window.removeEventListener('scroll', schedule, true);
      window.removeEventListener('resize', schedule);
      host.remove();
    });
    update();
  }

  if (document.body) mount();
  else document.addEventListener('DOMContentLoaded', mount, {once: true});
})();
