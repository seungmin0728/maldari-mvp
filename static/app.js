
/* ===== 말다리 — 채팅 앱 로직 (v3.5) ===== */
(function () {
  'use strict';
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const chatMessages = $('#chatMessages');
  const chatInput = $('#chatInput');
  const chatInputWrap = document.querySelector('.chat-input-bar');
  const sendBtn = $('#sendBtn');
  const fileBtn = $('#fileBtn');
  const fileInput = $('#fileInput');
  const fileChip = $('#fileChip');
  const fileChipName = $('#fileChipName');
  const fileChipRemove = $('#fileChipRemove');
  const voiceBtn = $('#voiceBtn');
  const loadingOverlay = $('#loadingOverlay');

  let state = {
    messages: [], userMessage: '', maskedMessage: '', sourceText: '', questions: [], answers: {},
    summary: '', caution: '없음', refused: false, refinedPrompt: '', result: '',
    fileContent: '', fileName: '', mode: 'normal', emotion_support: false, isProcessing: false,
    typingTimer: null,
  };

  const SUPPORTED = ['.txt','.csv','.json','.md','.html','.htm','.py','.js','.css','.xml','.yaml','.yml','.log','.ini','.cfg','.conf','.sh','.bat'];

  function maskPII(t) {
    t = t.replace(/(?<!\d)(\d{6}[1-4]\d{6}|\d{6}-[1-4]\d{6})(?!\d)/g, '[주민등록번호]');
    t = t.replace(/(?<!\d)(01[016-9]\d{7,8}|01[016-9]-\d{3,4}-\d{4})(?!\d)/g, '[전화번호]');
    t = t.replace(/\d+(?:[-\s]\d+)*/g, function(m) { const d = m.replace(/\D/g,''); return d.length>=10?'[계좌번호]':m; });
    t = t.replace(/(?<=이름|성명|세대주|호칭|엄마|아빠|할머니|할아버지|할배|아버님|어머님|부인|신랑|신부|사위|딸|아들|누나|형|언니|오빠|동생|\s|:)\s*([\uAC00-\uD7A3]{2,4})\b/gi, '○○○');
    return t;
  }
  function isTextFile(n) { const e = n.substring(n.lastIndexOf('.')).toLowerCase(); return SUPPORTED.includes(e); }
  function readFile(f) { return new Promise(function(r,rej) { const rd = new FileReader(); rd.onload = function(e){r(e.target.result);}; rd.onerror = function(){rej(new Error('실패'));}; rd.readAsText(f); }); }
  function attachFile(file) {
    if (!isTextFile(file.name)) { alert('텍스트 파일만 지원해요.'); fileInput.value=''; return; }
    readFile(file).then(c => { state.fileContent=c; state.fileName=file.name; fileChipName.textContent=file.name; fileChip.classList.remove('hidden'); }).catch(e => { alert('오류: '+e.message); fileInput.value=''; });
  }
  function removeFile() { state.fileContent=''; state.fileName=''; fileChip.classList.add('hidden'); fileInput.value=''; }
  function getFullMsg() {
    let m = state.userMessage;
    if (state.fileContent) { const p = state.fileContent.substring(0,3000); const mo = state.fileContent.length>3000?'... (이하 생략)':''; m = '[파일: '+state.fileName+']\n'+p+mo+'\n\n'+m; }
    return m;
  }
  function scrollBottom() {
    const chatMain = document.getElementById('chatMain');
    if (chatMain) chatMain.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }

  // 타이핑 표시
  function showTyping() {
    const div = document.createElement('div');
    div.className = 'typing-indicator';
    const b = document.createElement('div');
    b.className = 'msg-bubble typing-bubble';
    b.innerHTML = '<span></span><span class="typing-dots"><span></span><span></span><span></span></span> AI 가 답장을 준비 중이에요…';
    div.appendChild(b);
    chatMessages.appendChild(div);
    scrollBottom();
    state.isBuildingRunning = true;
    return div;
  }
  function removeTyping(typingEl) {
    if (typingEl && typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);
    state.isBuildingRunning = false;
  }

  function formatResult(raw) {
    if (!raw) return '';
    return raw;
  }

  function addMsg(role, type, content, extra) {
    state.messages.push({role, type, content, questions: extra&&extra.questions});
    const div = document.createElement('div');
    div.className = 'chat-message '+role;
    if (type === 'result') {
      // 고지서 풀이(sourceText) 결과면 간소화된 UI
      if (state.sourceText && state.sourceText.trim()) {
        const b = document.createElement('div');
        b.className = 'msg-bubble result-bubble';
        b.id = 'resultBubble';
        // 이전 resultBubble 제거 (중복 id 방지)
        const oldBubble = document.getElementById('resultBubble');
        if (oldBubble && oldBubble !== b) oldBubble.id = '';
        b.innerHTML = '<div class="result-label">결과</div>'+escHTML(content).replace(/\n/g, '<br>');
        div.appendChild(b);
        const copyWrap = document.createElement('div');
        copyWrap.style.cssText = 'display:flex;gap:0.3rem;margin-bottom:0.4rem;';
        const cb = document.createElement('button');
        cb.className = 'qr-btn';
        cb.textContent = '복사';
        cb.addEventListener('click', () => copyText(state.result));
        copyWrap.appendChild(cb);

        div.appendChild(copyWrap);
        // [다른 고지서 보기] — 붙여 넣기 카드 다시 띄우기
        const anotherBtn = document.createElement('button');
        anotherBtn.className = 'qr-btn';
        anotherBtn.textContent = '다른 고지서 보기';
        anotherBtn.addEventListener('click', () => { renderNeedsInputScreen(); scrollToBottom(); });
        div.appendChild(anotherBtn);
        // [처음으로]
        const resetBtn = document.createElement('button');
        resetBtn.className = 'qr-btn';
        resetBtn.textContent = '처음으로';
        resetBtn.addEventListener('click', resetForNewRequest);
        div.appendChild(resetBtn);
        // chatMessages에 추가
        chatMessages.appendChild(div);
        scrollToResult();
        highlightResult();
        chatInputWrap.classList.remove('question-mode');
        chatInput.disabled = true; sendBtn.disabled = true;
        chatInput.placeholder = '새 부탁은 아래 버튼을 눌러 주세요.';
        return;
      }

      // caution 경고 박스 (건강/법률/금융일 때만)
      if (state.caution !== '없음') {
        const cautionBox = document.createElement('div');
        cautionBox.className = 'caution-box';
        cautionBox.innerHTML = '<span class="caution-icon">⚠️</span> 중요한 결정 전에는 꼭 전문가에게 확인하세요.';
        div.appendChild(cautionBox);
      }
      const b = document.createElement('div');
      b.className = 'msg-bubble result-bubble';
      b.id = 'resultBubble';
      // 이전 resultBubble 제거 (중복 id 방지)
      const oldBubble = document.getElementById('resultBubble');
      if (oldBubble && oldBubble !== b) oldBubble.id = '';
      b.innerHTML = '<div class="result-label">결과</div>'+escHTML(content).replace(/\n/g, '<br>');
      div.appendChild(b);
      const copyWrap = document.createElement('div');
      copyWrap.style.cssText = 'display:flex;gap:0.3rem;margin-bottom:0.4rem;';
      const cb = document.createElement('button');
      cb.className = 'qr-btn';
      cb.textContent = '복사';
      cb.addEventListener('click', () => copyText(state.result));
      copyWrap.appendChild(cb);

      div.appendChild(copyWrap);
      // "마음에 안 드시면 눌러 보세요" 섹션
      const fixSection = document.createElement('div');
      fixSection.className = 'fix-section';
      const fixLabel = document.createElement('div');
      fixLabel.className = 'fix-label';
      fixLabel.textContent = '마음에 안 드시면 눌러 보세요';
      fixSection.appendChild(fixLabel);
      const fixBtns = ['더 짧게', '더 길게', '더 다정하게', '더 쉬운 말로', '더 격식 있게', '다시 써 줘'];
      fixBtns.forEach(fixType => {
        const btn = document.createElement('button');
        btn.className = 'qr-btn fix-btn';
        btn.textContent = fixType;
        btn.addEventListener('click', () => handleFix(fixType));
        fixSection.appendChild(btn);
      });
      div.appendChild(fixSection);
      // "직접 고쳐 달라고 하기" 입력 + 버튼
      const directFixSection = document.createElement('div');
      directFixSection.className = 'direct-fix-section';
      const directFixLabel = document.createElement('div');
      directFixLabel.className = 'direct-fix-label';
      directFixLabel.textContent = '직접 고쳐 달라고 하기';
      directFixSection.appendChild(directFixLabel);
      const inputWrap = document.createElement('div');
      inputWrap.className = 'direct-fix-input-wrap';
      const fixInput = document.createElement('input');
      fixInput.type = 'text';
      fixInput.className = 'direct-fix-input';
      fixInput.placeholder = '예: 관리사무소 소장님께 보내는 걸로 바꿔 줘, 연락처는 문자로 달라고 해 줘';
      const fixBtn = document.createElement('button');
      fixBtn.className = 'qr-btn direct-fix-btn';
      fixBtn.textContent = '고치기';
      fixBtn.addEventListener('click', () => handleFix(fixInput.value.trim()));
      fixInput.addEventListener('keydown', (e) => { if(e.key==='Enter'&&!e.shiftKey){ e.preventDefault(); handleFix(fixInput.value.trim()); } });
      inputWrap.appendChild(fixInput);
      inputWrap.appendChild(fixBtn);
      directFixSection.appendChild(inputWrap);
      div.appendChild(directFixSection);
      // "AI에게 이렇게 부탁했어요" 접었다 펴기
      const promptSection = document.createElement('div');
      promptSection.className = 'prompt-section';
      const promptToggle = document.createElement('button');
      promptToggle.className = 'qr-btn prompt-toggle';
      promptToggle.textContent = 'AI에게 이렇게 부탁했어요 ▼';
      promptToggle.addEventListener('click', () => toggleShowPrompt(promptToggle, promptContentDiv));
      promptSection.appendChild(promptToggle);
      const promptContentDiv = document.createElement('div');
      promptContentDiv.className = 'prompt-content';
      promptContentDiv.style.display = 'none';
      promptContentDiv.innerHTML = '<div class="prompt-label">정리된 요청문</div><pre class="prompt-text">' + escHTML(state.refinedPrompt) + '</pre>';
      promptSection.appendChild(promptContentDiv);
      div.appendChild(promptSection);
      state.promptSection = promptSection;
      state.promptContentDiv = promptContentDiv;
      // [새로 부탁하기] 버튼
      const newReqBtn = document.createElement('button');
      newReqBtn.className = 'qr-btn new-request-btn';
      newReqBtn.textContent = '새로 부탁하기';
      newReqBtn.addEventListener('click', resetForNewRequest);
      div.appendChild(newReqBtn);
    } else if (type === 'question') {
      const b = document.createElement('div');
      b.className = 'msg-bubble';
      b.textContent = content;
      div.appendChild(b);
      if (extra && extra.questions && extra.questions.length) {
        const qc = document.createElement('div');
        qc.className = 'quick-replies';
        extra.questions.forEach((q, idx) => {
          const g = document.createElement('div');
          g.style.cssText = 'display:flex;flex-direction:column;gap:0.25rem;';
          const lbl = document.createElement('div');
          lbl.style.cssText = 'font-size:0.72rem;color:#888;margin-bottom:0.2rem;';
          lbl.textContent = (idx+1)+'. '+q.question;
          g.appendChild(lbl);
          q.options.forEach(opt => {
            const btn = document.createElement('button');
            btn.className = 'qr-btn';
            btn.textContent = opt;
            btn.dataset.qi = idx; btn.dataset.ans = opt;
            btn.addEventListener('click', () => handleQR(idx, opt, btn));
            g.appendChild(btn);
          });
          const wb = document.createElement('button');
          wb.className = 'qr-btn';
          wb.textContent = '직접 쓰기';
          wb.dataset.qi = idx; wb.dataset.ans = '__write__';
          wb.addEventListener('click', () => startWrite(idx, wb));
          g.appendChild(wb);
          const dk = document.createElement('button');
          dk.className = 'qr-btn';
          dk.textContent = '잘 모르겠어요';
          dk.dataset.qi = idx; dk.dataset.ans = '잘 모르겠어요';
          dk.addEventListener('click', () => handleQR(idx, '잘 모르겠어요', dk));
          g.appendChild(dk);
          qc.appendChild(g);
        });
        div.appendChild(qc);
        // 선택된 답변 요약 영역
        const summaryDiv = document.createElement('div');
        summaryDiv.className = 'answer-summary';
        summaryDiv.id = 'answerSummary_' + Date.now();
        div.appendChild(summaryDiv);
        updateAnswerSummary(summaryDiv, state.questions, state.answers);
        // [이대로 만들기] 버튼
        const makeBtn = document.createElement('button');
        makeBtn.className = 'qr-btn make-it-btn';
        makeBtn.textContent = '이대로 만들기 ▶';
        makeBtn.addEventListener('click', makeIt);
        div.appendChild(makeBtn);
      }
    } else if (type === 'file') {
      const b = document.createElement('div');
      b.className = 'msg-bubble file-bubble';
      b.innerHTML = '<span class="file-icon">파일</span> '+escHTML(content);
      div.appendChild(b);
    } else if (type === 'typing') {
      // 타이핑 표시는 addMsg 로 추가하지 않음 (별도 관리)
    } else {
      const b = document.createElement('div');
      b.className = 'msg-bubble';
      b.textContent = content;
      div.appendChild(b);
    }
    chatMessages.appendChild(div);
    if (type === 'result') {
      scrollToResult();
      highlightResult();
    } else {
      scrollBottom();
    }
  }

  function escHTML(s) { const d = document.createElement('div'); d.textContent = s; return d.innerHTML; }

  function updateAnswerSummary(summaryDiv, questions, answers) {
    if (!summaryDiv) return;
    const items = [];
    questions.forEach((q, idx) => {
      const ans = answers[idx];
      let label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      const suffix = label.endsWith('?') ? '' : ':';
      if (ans === undefined || ans === null) {
        items.push('<div class="summary-item"><strong>' + escHTML(label) + suffix + '</strong> <span class="summary-empty">아직 안 골랐어요</span></div>');
      } else {
        items.push('<div class="summary-item"><strong>' + escHTML(label) + suffix + '</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>');
      }
    });
    if (items.length === 0) {
      summaryDiv.innerHTML = '<div class="summary-empty-all">선택한 답변이 없어요. 보기를 눌러 주세요.</div>';
    } else {
      summaryDiv.innerHTML = items.join('');
    }
  }

  function renderCrisisScreen() {
    chatMessages.innerHTML = '';
    const msg = document.createElement('div');
    msg.className = 'chat-message assistant';
    msg.innerHTML = '\
      <div class="crisis-bubble">\
        <p class="crisis-main">지금 많이 힘드시군요. 혼자 견디지 않으셔도 돼요.</p>\
        <p class="crisis-sub">자살예방 상담전화 109는 24시간 언제든 이야기를 들어 줘요.</p>\
        <a id="crisisTel109" class="crisis-tel-btn" href="tel:109">109에 전화하기</a>\
        <p class="crisis-emergency">위험한 상황이면 바로 119나 112에 전화하세요.</p>\
        <button class="crisis-contact-btn" id="crisisContactBtn">가족이나 친구에게 연락하기 문자 쓰기</button>\
        <button class="crisis-reset-btn" id="crisisResetBtn">처음으로</button>\
      </div>\
    ';
    chatMessages.appendChild(msg);
    scrollBottom();
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInput.placeholder = '무엇을 도와드릴까요?';
    document.getElementById('crisisContactBtn').addEventListener('click', () => {
      state.questions = []; state.answers = {};
      state.userMessage = '가족에게 지금 힘들다고 연락하는 짧은 문자 써 줘';
      addMsg('user', 'text', state.userMessage);
      state.mode = 'normal';
      doClarify(undefined, undefined);
    });
    document.getElementById('crisisResetBtn').addEventListener('click', () => {
      resetForNewRequest();
      buildWelcome();
      pushHistory('welcome');
      updateInputBarVisibility();
      chatInput.focus();
    });
  }

  function renderSupportScreen() {
    chatMessages.innerHTML = '';
    const msg = document.createElement('div');
    msg.className = 'chat-message assistant';
    msg.innerHTML = '\
      <div class="support-bubble">\
        <p class="support-main">많이 외롭고 힘드셨겠어요. 이렇게 말씀해 주셔서 고마워요.</p>\
        <button class="support-contact-btn" id="supportContactBtn">보고 싶은 분께 안부 문자 쓰기</button>\
        <button class="support-reset-btn" id="supportResetBtn">처음으로</button>\
      </div>\
    ';
    chatMessages.appendChild(msg);
    scrollBottom();
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInput.placeholder = '무엇을 도와드릴까요?';
    document.getElementById('supportContactBtn').addEventListener('click', () => {
      state.questions = []; state.answers = {};
      state.userMessage = '보고 싶은 분께 안부 쓰는 짧은 문자 써 줘';
      addMsg('user', 'text', state.userMessage);
      state.mode = 'normal';
      doClarify(undefined, undefined);
    });
    document.getElementById('supportResetBtn').addEventListener('click', () => {
      resetForNewRequest();
      buildWelcome();
      pushHistory('welcome');
      updateInputBarVisibility();
      chatInput.focus();
    });
  }

  function renderNeedsInputScreen() {
    state.isBuildingRunning = false;
    state.isProcessing = false;
    chatMessages.innerHTML = '';
    const msg = document.createElement('div');
    msg.className = 'chat-message assistant';
    msg.innerHTML = `
      <div class="needs-input-bubble">
        <p class="needs-input-prompt">받은 문자나 안내문을 그대로 붙여 넣어 주세요.<br>종이 고지서라면 🎤 버튼을 누르고 금액과 날짜만 읽어 주셔도 돼요.</p>
        <textarea id="needsInputText" rows="6" placeholder="여기에 받은 문자나 안내문을 그대로 붙여 넣어 주세요…"></textarea>
        <div class="needs-input-actions">
          <button id="needsInputVoice" class="needs-input-voice-btn" title="음성 입력">🎤</button>
          <button id="needsInputConfirm">확인</button>
        </div>
      </div>
    `;
    chatMessages.appendChild(msg);
    scrollBottom();
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInputWrap.classList.add('hidden');
    chatInput.placeholder = '내용을 붙여 넣은 뒤 확인을 눌러 주세요.';
    const confirmBtn = document.getElementById('needsInputConfirm');
    const textarea = document.getElementById('needsInputText');
    const voiceBtn = document.getElementById('needsInputVoice');

    // 🎤 음성 인식
    if (voiceBtn) {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (SR) {
        const rec = new SR();
        rec.lang = 'ko-KR';
        rec.continuous = false;
        rec.interimResults = false;
        rec.onresult = function(e) {
          textarea.value = e.results[0][0].transcript;
          textarea.focus();
        };
        rec.onerror = function(e) {
          if (e.error === 'not-allowed') {
            voiceBtn.disabled = true;
            voiceBtn.title = '음성 권한 필요';
          }
        };
        voiceBtn.addEventListener('click', function() {
          if (!rec) return;
          try {
            voiceBtn.style.opacity = '0.5';
            rec.start();
          } catch(e) {}
        });
      } else {
        voiceBtn.style.display = 'none';
      }
    }
    confirmBtn.addEventListener('click', async () => {
      const text = textarea.value.trim();
      if (!text) return;
      if (state.isBuildingRunning) return;
      msg.remove();
      chatInputWrap.classList.remove('hidden');
      const newMsg = text;
      addMsg('user', 'text', text);
      state.userMessage = newMsg;
      state.questions = [];
      state.answers = {};
      state.mode = 'normal';
      state.maskedMessage = maskPII(text);
      state.sourceText = text;
      await doBuildRun();
    });
    textarea.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { confirmBtn.click(); }
    });
    textarea.focus();
  }

  function updateAnswerSummaryForIndex(idx) {
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv && state.questions && state.questions[idx]) {
      const q = state.questions[idx];
      const ans = state.answers[idx];
      const label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      let html = '';
      if (ans === undefined || ans === null) {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-empty">아직 안 골랐어요</span></div>';
      } else {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>';
      }
      // 해당 인덱스의 item만 교체
      const items = summaryDiv.querySelectorAll('.summary-item');
      if (items[idx]) { items[idx].outerHTML = html; }
      else { summaryDiv.innerHTML = html + summaryDiv.innerHTML; }
    }
  }

  function handleQR(idx, ans, btn) {
    if (state.isProcessing) return;
    // 토글: 이미 선택된 답이면 해제
    if (state.answers[idx] === ans) {
      delete state.answers[idx];
      btn.classList.remove('written'); btn.disabled = false;
      // 요약 업데이트
      const summaryDiv = document.querySelector('.answer-summary');
      if (summaryDiv) updateAnswerSummary(summaryDiv, state.questions, state.answers);
      return;
    }
    // 기존 선택 해제
    $$('.qr-btn').forEach(b => { if (b.dataset.qi == idx && b.classList.contains('written')) { b.classList.remove('written'); b.disabled = false; } });
    state.answers[idx] = ans;
    btn.classList.add('written'); btn.disabled = true;
    // 요약 업데이트
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv) updateAnswerSummary(summaryDiv, state.questions, state.answers);
  }

  let writeInlineWrap = null;
  function startWrite(idx, btn) {
    if (state.isProcessing) return;
    // 이미 인라인 입력이 있으면 닫고 새로 열기
    if (writeInlineWrap) {
      writeInlineWrap.remove();
      writeInlineWrap = null;
    }
    // 같은 인덱스의 inline이 이미 있으면 교체
    if (state.writeInline && state.writeIdx === idx) {
      // placeholder만 변경
      chatInput.placeholder = '직접 답변을 입력해 주세요';
      chatInput.focus();
      return;
    }
    state.writeIdx = idx;
    state.writeInline = true;
    chatInput.placeholder = '답변을 입력하거나 보기를 눌러주세요';
    chatInput.focus();
    // 인라인 입력 UI를 해당 질문 카드 아래에 추가
    const qrCard = btn.closest('.qr-question-card') || btn.parentElement.parentElement;
    if (writeInlineWrap) writeInlineWrap.remove();
    writeInlineWrap = document.createElement('div');
    writeInlineWrap.className = 'write-inline-wrap';
    writeInlineWrap.innerHTML = `
      <span class="write-inline-label">직접 입력:</span>
      <input type="text" class="write-inline-input" placeholder="답변을 직접 입력해 주세요" maxlength="100">
      <button class="write-inline-btn">확인</button>
    `;
    const quickReplies = document.querySelector('.quick-replies');
    if (quickReplies) {
      quickReplies.after(writeInlineWrap);
    } else if (qrCard) {
      qrCard.after(writeInlineWrap);
    }
    const inlineInput = writeInlineWrap.querySelector('.write-inline-input');
    const inlineBtn = writeInlineWrap.querySelector('.write-inline-btn');
    const submitInline = () => {
      const v = inlineInput.value.trim();
      if (!v) { inlineInput.focus(); return; }
      state.answers[idx] = v;
      state.writeInline = false;
      state.writeIdx = null;
      if (writeInlineWrap) { writeInlineWrap.remove(); writeInlineWrap = null; }
      chatInput.placeholder = '답변을 입력하거나 보기를 눌러주세요';
      chatInput.focus();
      updateAnswerSummaryForIndex(idx);
    };
    inlineBtn.addEventListener('click', submitInline);
    inlineInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submitInline(); }
    });
    setTimeout(() => inlineInput.focus(), 50);
  }

  function makeIt() {
    if (state.isProcessing) return;
    if (state.questions.length === 0) { addMsg('system','text','질문이 없어요. 먼저 부탁을 말씀해 주세요.'); return; }
    // 답하지 않은 질문이 절반 이상이면 확인 화면
    const unanswered = state.questions.filter((q, i) => state.answers[i] === undefined || state.answers[i] === null || String(state.answers[i]).trim() === '');
    if (unanswered.length > state.questions.length / 2) {
      showUnansweredConfirm(unanswered);
      return;
    }
    doBuildRun();
  }

  function showUnansweredConfirm(unanswered) {
    chatMessages.innerHTML = '';
    const msg = document.createElement('div');
    msg.className = 'chat-message assistant';
    const qlist = unanswered.slice(0, 5).map(q => '<div class="unanswered-q">• ' + escHTML(q.question) + '</div>').join('');
    const more = unanswered.length > 5 ? '<div class="unanswered-more">외 ' + (unanswered.length - 5) + '개 질문 더</div>' : '';
    msg.innerHTML = `
      <div class="unanswered-card">
        <p class="unanswered-title">몇 가지만 더 골라 주시면 훨씬 자연스러워져요.</p>
        <div class="unanswered-list">${qlist}${more}</div>
        <div class="unanswered-actions">
          <button class="qr-btn" id="stillMakeBtn">그래도 만들기</button>
          <button class="qr-btn" id="backToQuestionsBtn">질문으로 돌아가기</button>
        </div>
      </div>
    `;
    chatMessages.appendChild(msg);
    scrollBottom();
    chatInput.disabled = true; sendBtn.disabled = true;
    document.getElementById('stillMakeBtn').addEventListener('click', () => {
      chatMessages.innerHTML = '';
      doBuildRun();
    });
    document.getElementById('backToQuestionsBtn').addEventListener('click', () => {
      chatMessages.innerHTML = '';
      const qt = state.questions.length === 1 ? state.questions[0].question : state.summary;
      addMsg('assistant','question', qt, {questions: state.questions});
      chatInputWrap.classList.add('question-mode');
      chatInput.placeholder = '위의 보기를 눌러 답해 주세요';
      chatInput.disabled = true; sendBtn.disabled = true;
      chatInput.focus();
    });
  }

  function toggleShowPrompt(promptToggleBtn, promptContentDiv) {
    const isHidden = promptContentDiv.style.display === 'none';
    promptContentDiv.style.display = isHidden ? 'block' : 'none';
    promptToggleBtn.textContent = isHidden ? 'AI에게 이렇게 부탁했어요 ▲' : 'AI에게 이렇게 부탁했어요 ▼';
  }

  function resetForNewRequest() {
    if (state.isProcessing) return;
    // 이전 부탁 상태 전부 초기화
    state.messages = [];
    state.userMessage = '';
    state.maskedMessage = '';
    state.sourceText = '';
    state.questions = [];
    state.answers = {};
    state.summary = '';
    state.caution = '없음';
    state.refused = false;
    state.refinedPrompt = '';
    state.result = '';
    state.fileContent = '';
    state.fileName = '';
    state.mode = 'normal';
    // 입력칸 다시 활성화
    chatInputWrap.classList.remove('question-mode');
    chatInput.disabled = false;
    sendBtn.disabled = false;
    chatInput.placeholder = '무엇을 도와드릴지 편하게 말씀하세요';
    chatInput.value = '';
    chatInput.focus();
    buildWelcome();
  }

  async function handleFix(fixTypeOrText) {
    if (state.isProcessing) return;
    if (!state.refinedPrompt) { addMsg('system','text','고칠 요청문이 없어요. 먼저 결과를 만들어 주세요.'); return; }
    state.isProcessing = true;
    const typingEl = showTyping();
    chatInput.disabled = true; sendBtn.disabled = true;
    try {
      let fix_type = '다시 써 줘';
      if (typeof fixTypeOrText === 'string' && fixTypeOrText.trim()) {
        const trimmed = fixTypeOrText.trim();
        const allowed = ['더 짧게', '더 길게', '더 다정하게', '더 쉬운 말로', '더 격식 있게', '다시 써 줘'];
        if (allowed.includes(trimmed)) {
          fix_type = trimmed;
        } else {
          fix_type = trimmed;
        }
      }
      const resp = await fetch('/api/fix', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({refined_prompt:state.refinedPrompt, last_result:state.result, fix_type:fix_type}) });
      if (!resp.ok) throw new Error('오류');
      const data = await resp.json();
      state.refinedPrompt = data.refined_prompt || state.refinedPrompt;
      state.result = data.result || state.result;
      removeTyping(typingEl);
      // 결과 업데이트
      const resultBubble = document.getElementById('resultBubble');
      if (resultBubble) {
        resultBubble.innerHTML = '<div class="result-label">결과</div>'+escHTML(state.result);
        scrollToResult();
        highlightResult();
      }
      // 프롬프트 섹션 업데이트
      if (state.promptContentDiv) {
        state.promptContentDiv.innerHTML = '<div class="prompt-label">정리된 요청문</div><pre class="prompt-text">' + escHTML(state.refinedPrompt) + '</pre>';
      }
      // 프롬프트 섹션 업데이트
    } catch(e) {
      removeTyping(typingEl);
      showApiError(e);
    } finally {
      state.isProcessing = false;
    }
    chatInputWrap.classList.remove('question-mode');
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInput.placeholder = '결과를 확인하세요. 새 부탁은 아래 버튼을 누르세요.';
  }

  async function doClarify(prevAns, qIdx) {
    state.isProcessing = true;
    const typingEl = showTyping();
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInput.placeholder = 'AI 가 답장을 준비 중이에요…';
    try {
      const full = getFullMsg();
      const masked = maskPII(full);
      state.maskedMessage = masked;
      const arr = [];
      state.questions.forEach((q, i) => { if (state.answers[i]!==undefined) arr.push({question:q.question, answer:state.answers[i]}); });
      if (prevAns!==undefined && qIdx!==undefined) { state.answers[qIdx]=prevAns; arr.push({question:state.questions[qIdx].question, answer:prevAns}); }
      const resp = await fetch('/api/clarify', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_message:masked, answers:arr}) });
      if (!resp.ok) throw new Error('오류');
      let data;
      try {
        data = await resp.json();
      } catch(e) {
        // JSON 파싱 실패 — 한 번 다시 요청
        const resp2 = await fetch('/api/clarify', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_message:masked, answers:arr}) });
        if (!resp2.ok) throw new Error('재시도 오류');
        try {
          data = await resp2.json();
        } catch(e2) {
          throw new Error('JSON 파싱 실패');
        }
      }
      state.questions = data.questions || []; state.summary = data.summary || '';
      state.caution = data.caution || '없음'; state.refused = data.refused || false;
      state.mode = data.mode || 'normal';
      state.emotion_support = data.emotion_support || false;
      if (state.mode === 'crisis') { renderCrisisScreen(); return; }
      if (state.mode === 'support') { renderSupportScreen(); return; }
      if (state.mode === 'welcome') { buildWelcome(); pushHistory('welcome'); updateInputBarVisibility(); return; }
      if (state.mode === 'needs_input') { renderNeedsInputScreen(); return; }
      if (state.questions.length === 0 && !state.isBuildingRunning) { await doBuildRun(); return; }
      if (state.refused) {
        addMsg('system','text','이런 부탁은 도와드리기 어려워요: '+data.summary);
        state.questions = [];
        chatInput.placeholder = '무엇을 도와드릴지 편하게 말씀하세요';
        chatInput.focus();
        return;
      }
      if (state.questions.length === 0 && !state.isBuildingRunning) { await doBuildRun(); return; }
      const qt = state.questions.length===1 ? state.questions[0].question : state.summary;
      addMsg('assistant','question', qt, {questions: state.questions});
      // 질문 표시 중: 입력창 비활성화
      chatInputWrap.classList.add('question-mode');
      chatInput.placeholder = '위의 보기를 눌러 답해 주세요';
      chatInput.disabled = true; sendBtn.disabled = true;
      chatInput.focus();
    } catch(e) {
      removeTyping(typingEl);
      chatInputWrap.classList.remove('question-mode');
      if (e.message === 'JSON 파싱 실패') {
        addMsg('system','text','AI 응답을 읽는 데 실패했어요. 잠시 후 다시 눌러 주세요.');
        chatInput.disabled = false; sendBtn.disabled = false;
        state.isProcessing = false;
        state.isBuildingRunning = false;
        chatInput.placeholder = '무엇을 도와드릴지 편하게 말씀하세요';
        chatInput.focus();
      } else {
        showApiError(e);
      }
    } finally {
      // 모든 경로에서 typing 정리 및 isBuildingRunning 초기화
      if (typingEl && typingEl.parentNode) typingEl.parentNode.removeChild(typingEl);
      state.isBuildingRunning = false;
      state.isProcessing = false;
      chatInput.disabled = false;
      sendBtn.disabled = false;
    }
  }
  function updateAnswerSummaryForIndex(idx) {
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv && state.questions && state.questions[idx]) {
      const q = state.questions[idx];
      const ans = state.answers[idx];
      const label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      let html = '';
      if (ans === undefined || ans === null) {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-empty">아직 안 골랐어요</span></div>';
      } else {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>';
      }
      // 해당 인덱스의 item만 교체
      const items = summaryDiv.querySelectorAll('.summary-item');
      if (items[idx]) { items[idx].outerHTML = html; }
      else { summaryDiv.innerHTML = html + summaryDiv.innerHTML; }
    }
  }

  async function doBuildRun() {
    state.isProcessing = true;
    const typingEl = showTyping();
    chatInput.disabled = true; sendBtn.disabled = true;
    chatInput.placeholder = 'AI 가 결과를 만들고 있어요…';
    try {
      // sourceText가 있으면 고지서 풀이 전용 엔드포인트 사용
      if (state.sourceText && state.sourceText.trim()) {
        const arr = [];
        state.questions.forEach((q,i) => { arr.push({question:q.question, answer:state.answers[i]||'잘 모르겠어요'}); });
        const br = await fetch('/api/explain-bill', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({source_text:state.sourceText}) });
        if (!br.ok) throw new Error('빌드 오류');
        const bd = await br.json();
        state.result = '';
        if (bd.notice) {
          state.result = bd.notice;
        } else {
          state.result = `${bd.money ? '💰 내야 할 돈: ' + bd.money : ''}${bd.due ? '\n📅 언제까지: ' + bd.due : ''}${bd.todo ? '\n✅ 해야 할 일: ' + bd.todo : ''}${bd.tip ? '\n💡 알아 두면 좋은 점: ' + bd.tip : ''}`.trim();
        }
        removeTyping(typingEl);
        chatInput.disabled = true;
        sendBtn.disabled = true;
        chatInputWrap.classList.remove('question-mode');
        chatInput.placeholder = '새 부탁은 아래 버튼을 눌러 주세요.';
        state.isProcessing = false;
        addMsg('assistant','result', state.result);
        return;
      }

      const arr = [];
      state.questions.forEach((q,i) => { arr.push({question:q.question, answer:state.answers[i]||'잘 모르겠어요'}); });
      const br = await fetch('/api/build', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_message:state.maskedMessage, answers:arr, source_text:state.sourceText}) });
      if (!br.ok) throw new Error('빌드 오류');
      const bd = await br.json();
      state.refinedPrompt = bd.refined_prompt || '';
      const rr = await fetch('/api/run', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({refined_prompt:state.refinedPrompt, source_text:state.sourceText}) });
      if (!rr.ok) throw new Error('실행 오류');
      const rd = await rr.json();
      state.result = rd.result || '';
      removeTyping(typingEl);
      // 결과 화면: 입력칸 비활성화, [새로 부탁하기]만 사용 가능
      chatInput.disabled = true;
      sendBtn.disabled = true;
      chatInputWrap.classList.remove('question-mode');
      chatInput.placeholder = '결과를 확인하세요. 새 부탁은 아래 버튼을 누르세요.';
      state.isProcessing = false;
      addMsg('assistant','result', formatResult(state.result));
    } catch(e) {
      removeTyping(typingEl);
      chatInputWrap.classList.remove('question-mode');
      showApiError(e);
      chatInput.placeholder = '다시 시도해 주세요';
    }
  }
  function updateAnswerSummaryForIndex(idx) {
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv && state.questions && state.questions[idx]) {
      const q = state.questions[idx];
      const ans = state.answers[idx];
      const label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      let html = '';
      if (ans === undefined || ans === null) {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-empty">아직 안 골랐어요</span></div>';
      } else {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>';
      }
      // 해당 인덱스의 item만 교체
      const items = summaryDiv.querySelectorAll('.summary-item');
      if (items[idx]) { items[idx].outerHTML = html; }
      else { summaryDiv.innerHTML = html + summaryDiv.innerHTML; }
    }
  }

  async function sendMsg() {
    const t = chatInput.value.trim();
    if (!t && !state.fileContent) return;
    if (state.isProcessing) return;
    const ai = chatInput.dataset.ai; chatInput.dataset.ai = '';
    chatInput.value = '';
    // 질문 답변 중인 상태: 입력을 막고 안내만 표시
    if (state.questions.length > 0) {
      chatInput.value = '';
      chatInput.placeholder = '위의 보기를 눌러 답해 주세요';
      chatInput.focus();
      return;
    }
    // 직접 쓰기 인라인 입력 처리
    if (state.writeInline) {
      const v = chatInput.value.trim();
      if (!v) { chatInput.focus(); return; }
      state.answers[state.writeIdx] = v;
      state.writeInline = false;
      chatInput.value = '';
      chatInput.placeholder = '답변을 입력하거나 보기를 눌러주세요';
      chatInput.focus();
      updateAnswerSummaryForIndex(state.writeIdx);
      return;
    }
    // 질문 답변 중인 상태: 보기/직접쓰기 후 답변 기록만 하고 API 호출 안 함
    if (state.questions.length > 0) {
      const idx = (ai !== '') ? parseInt(ai, 10) : undefined;
      if (idx !== undefined && idx >= 0 && idx < state.questions.length) {
        state.answers[idx] = t;
        // 해당 질문의 다른 선택 해제
        $$('.qr-btn').forEach(b => { if (b.dataset.qi == idx && b.classList.contains('written')) { b.classList.remove('written'); b.disabled = false; } });
        addMsg('user', 'text', t);
        chatInput.placeholder = '답변을 입력하거나 보기를 눌러주세요';
        chatInput.focus();
      } else {
        // 질문 답변 중인데 인덱스 없음 — 새 부탁으로 간주하고 state 초기화 후 doClarify
        state.questions = [];
        state.answers = {};
        state.userMessage = t;
        state.sourceText = '';
        addMsg('user','text', t);
        await doClarify(undefined, undefined);
      }
      return;
    }
    state.userMessage = t;
    state.sourceText = '';
    addMsg('user','text', t);
    await doClarify(undefined, undefined);
  }

  function copyText(t) {
    const textToCopy = t || state.result || '';
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(textToCopy).then(() => showCopyFeedback()).catch(() => {});
    } else {
      const ta = document.createElement('textarea');
      ta.value = textToCopy; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); } catch(e) {}
      document.body.removeChild(ta);
      showCopyFeedback();
    }
  }
  function updateAnswerSummaryForIndex(idx) {
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv && state.questions && state.questions[idx]) {
      const q = state.questions[idx];
      const ans = state.answers[idx];
      const label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      let html = '';
      if (ans === undefined || ans === null) {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-empty">아직 안 골랐어요</span></div>';
      } else {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>';
      }
      // 해당 인덱스의 item만 교체
      const items = summaryDiv.querySelectorAll('.summary-item');
      if (items[idx]) { items[idx].outerHTML = html; }
      else { summaryDiv.innerHTML = html + summaryDiv.innerHTML; }
    }
  }
  function showCopyFeedback() {
    const btn = document.querySelector('.result-bubble + .qr-btn');
    if (btn && btn.textContent === '복사') {
      btn.textContent = '복사했어요';
      setTimeout(() => { if (btn) btn.textContent = '복사'; }, 2000);
    }
  }
  function updateAnswerSummaryForIndex(idx) {
    const summaryDiv = document.querySelector('.answer-summary');
    if (summaryDiv && state.questions && state.questions[idx]) {
      const q = state.questions[idx];
      const ans = state.answers[idx];
      const label = q.question.length > 20 ? q.question.substring(0, 20) + '…' : q.question;
      let html = '';
      if (ans === undefined || ans === null) {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-empty">아직 안 골랐어요</span></div>';
      } else {
        html = '<div class="summary-item"><strong>' + escHTML(label) + ':</strong> <span class="summary-value">' + escHTML(ans) + '</span></div>';
      }
      // 해당 인덱스의 item만 교체
      const items = summaryDiv.querySelectorAll('.summary-item');
      if (items[idx]) { items[idx].outerHTML = html; }
      else { summaryDiv.innerHTML = html + summaryDiv.innerHTML; }
    }
  }

  // API 오류 안내 표시
  function showApiError(err) {
    const status = err?.status || (typeof err === 'object' && err?.response?.status);
    const detail = (typeof err === 'object' && err?.response?.data?.detail) || '';
    let msg;
    if (status === 429) {
      msg = '잠깐 너무 많이 눌렀어요. 1분 뒤 다시 해 주세요.';
    } else if (status === 400 && detail.includes('too_long')) {
      msg = '글이 너무 길어요. 중요한 부분만 붙여 넣어 주세요.';
    } else if (status === 503) {
      msg = '지금 사용하는 분이 많아요. 잠시 후 다시 눌러 주세요.';
    } else {
      msg = '잠깐 문제가 생겼어요. 다시 눌러 주세요.';
    }
    addMsg('system', 'text', msg);
    removeTyping();
    state.isProcessing = false;
    state.isBuildingRunning = false;
    chatInput.disabled = false;
    sendBtn.disabled = false;
    chatInput.focus();
  }

  // 로딩 오버레이는 타이핑 표시로 대체 — 비상시만 사용
  function showLoad() { state.isProcessing=true; loadingOverlay.classList.remove('hidden'); sendBtn.disabled=true; }
  function hideLoad() { state.isProcessing=false; loadingOverlay.classList.add('hidden'); sendBtn.disabled=false; }

  let rec = null;
  function initVoice() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR || !voiceBtn) { if(voiceBtn) voiceBtn.disabled=true; return; }
    rec = new SR(); rec.lang='ko-KR'; rec.continuous=false; rec.interimResults=false;
    rec.onresult = function(e){ chatInput.value = e.results[0][0].transcript; chatInput.focus(); };
    rec.onerror = function(e){ if(e.error==='not-allowed'){ voiceBtn.disabled=true; voiceBtn.title='권한 필요'; } };
    voiceBtn.addEventListener('click', function(){ if(!rec) return; try{ voiceBtn.style.opacity='0.5'; rec.start(); }catch(e){} });
  }

  if (sendBtn) sendBtn.addEventListener('click', sendMsg);
  if (chatInput) chatInput.addEventListener('keydown', function(e){ if(e.key==='Enter'&&!e.shiftKey){ e.preventDefault(); sendMsg(); } });
  if (fileBtn) fileBtn.addEventListener('click', () => { fileInput.click(); });
  if (fileInput) fileInput.addEventListener('change', function(){ if(fileInput.files&&fileInput.files[0]) attachFile(fileInput.files[0]); });
  if (fileChipRemove) fileChipRemove.addEventListener('click', removeFile);
  const ib = document.querySelector('.chat-input-bar');
  if (ib) {
    ib.addEventListener('dragover', function(e){e.preventDefault();});
    ib.addEventListener('drop', function(e){ e.preventDefault(); const fs=e.dataTransfer.files; if(fs&&fs[0]) attachFile(fs[0]); });
  }
  // ===== 누락된 함수 복원 =====

  function updateInputBarVisibility() {
    if (!chatInputWrap) return;
    if (state.mode === 'crisis' || state.mode === 'support' || state.mode === 'needs_input') {
      chatInputWrap.classList.add('hidden');
    } else {
      chatInputWrap.classList.remove('hidden');
    }
  }

  function pushHistory(stateName) {
    try { history.pushState({page: stateName}, '', '#'+stateName); } catch(e) {}
  }

  function buildWelcome() {
    chatMessages.innerHTML = '';
    const welcomeDiv = document.createElement('div');
    welcomeDiv.className = 'chat-welcome';
    welcomeDiv.innerHTML = `
      <div class="welcome-bubble">
        <p>안녕하세요, 말다리예요 🌿</p>
        <p>평소 말투로 편하게 부탁해 보세요.<br>제가 빠진 정보를 여쭤보고, 부탁할 말을 정리해 드릴게요.</p>
        <div class="welcome-quick-replies">
          <button class="qr-btn scam-check-btn">🚨 받은 문자가 사기인지 봐 줘</button>
        </div>
        <div class="welcome-quick-replies">
          <button class="qr-btn" data-prompt="아들 결혼식 축사 써줘">아들 결혼식 축사 써줘</button>
          <button class="qr-btn" data-prompt="관리사무소에 누수 문의 글">관리사무소에 누수 문의 글</button>
        </div>
        <div class="welcome-quick-replies">
          <button class="qr-btn" data-prompt="받은 문자·안내문 풀어 줘">받은 문자·안내문 풀어 줘</button>
          <button class="qr-btn" data-prompt="아르바이트 자기소개 써줘">아르바이트 자기소개 써줘</button>
        </div>
      </div>
    `;
    chatMessages.appendChild(welcomeDiv);
    scrollBottom();
    wireExampleButtons();
  }

  // 글자 크기 버튼 연결 (페이지 로딩 시 한 번만 실행)
  (function initFontSizeButtons() {
    document.querySelectorAll('.fs-btn').forEach(btn => {
      btn.addEventListener('click', function() {
        const size = parseInt(this.dataset.size, 10);
        document.documentElement.style.setProperty('--font-size-base', size + 'px');
        localStorage.setItem('maldari-font-size', size);
        document.querySelectorAll('.fs-btn').forEach(b => b.classList.toggle('fs-active', b === btn));
      });
    });
    const saved = localStorage.getItem('maldari-font-size');
    if (saved) {
      document.documentElement.style.setProperty('--font-size-base', saved + 'px');
      document.querySelectorAll('.fs-btn').forEach(b => b.classList.toggle('fs-active', parseInt(b.dataset.size,10) === parseInt(saved,10)));
    }
  })();

  function scrollToResult() {
    const bubble = document.getElementById('resultBubble');
    if (bubble) {
      bubble.style.scrollMarginTop = '80px';
      requestAnimationFrame(() => {
        bubble.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    } else {
      scrollBottom();
    }
  }

  function highlightResult() {
    const bubble = document.getElementById('resultBubble');
    if (bubble) {
      bubble.classList.add('highlight-result');
      setTimeout(() => bubble.classList.remove('highlight-result'), 800);
    }
  }

  // 사기 확인: 붙여넣기 화면
  function showScamPasteScreen() {
    chatInputWrap.classList.add('hidden');
    chatInput.disabled = true; sendBtn.disabled = true;
    chatMessages.innerHTML = '';
    const card = document.createElement('div');
    card.className = 'chat-message assistant';
    card.innerHTML = `
      <div class="scam-check-card">
        <div class="scam-check-title">받은 문자 사기 확인</div>
        <div class="scam-check-guide">의심되는 문자 내용을 아래에 그대로 붙여 넣어 주세요.</div>
        <textarea class="scam-check-textarea" id="scamCheckInput" placeholder="예: 070-1234-5678 번호로 ‘정부 지원금 취소 안내…’ 문자가 왔어요…"></textarea>
        <div class="scam-check-actions">
          <button class="qr-btn scam-check-submit" id="scamCheckSubmit">확인</button>
        </div>
      </div>
    `;
    chatMessages.appendChild(card);
    scrollBottom();
    setTimeout(() => document.getElementById('scamCheckInput')?.focus(), 100);
    document.getElementById('scamCheckSubmit').addEventListener('click', handleScamCheckSubmit);
    document.getElementById('scamCheckInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleScamCheckSubmit(); }
    });
  }

  // 사기 확인: API 호출 + 결과 렌더링
  async function handleScamCheckSubmit() {
    const input = document.getElementById('scamCheckInput');
    if (!input) return;
    const text = input.value.trim();
    if (!text) { input.focus(); return; }
    const submitBtn = document.getElementById('scamCheckSubmit');
    submitBtn.disabled = true; submitBtn.textContent = '확인 중…';

    // 오류 표시용 div 준비 (재사용)
    let errorDiv = document.getElementById('scamCheckError');
    if (!errorDiv) {
      errorDiv = document.createElement('div');
      errorDiv.id = 'scamCheckError';
      errorDiv.style.cssText = 'margin-top:0.6rem;padding:0.6rem;background:#fdecea;border-radius:0.6rem;color:#b3261e;font-size:0.88rem;';
      const card = document.querySelector('.scam-check-card');
      if (card) card.appendChild(errorDiv);
    }
    errorDiv.textContent = '';

    try {
      const resp = await fetch('/api/scam-check', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text })
      });
      if (!resp.ok) {
        let detail = '';
        try { detail = (await resp.json()).detail || ''; } catch (_) {}
        const err = new Error('api');
        err.status = resp.status;
        err.detail = detail;
        throw err;
      }
      const data = await resp.json();
      renderScamResult(data);
    } catch(e) {
      let msg;
      const status = e?.status;
      const detail = e?.detail || '';
      if (status === 429) {
        msg = '잠깐 너무 많이 눌렀어요. 1분 뒤 다시 해 주세요.';
      } else if (status === 400 && detail === 'too_long') {
        msg = '글이 너무 길어요. 중요한 부분만 붙여 넣어 주세요.';
      } else if (status === 503) {
        msg = '지금 사용하는 분이 많아요. 잠시 후 다시 눌러 주세요.';
      } else {
        msg = '잠깐 문제가 생겼어요. 다시 눌러 주세요.';
      }
      errorDiv.textContent = msg;
    } finally {
      submitBtn.disabled = false; submitBtn.textContent = '확인';
      state.isProcessing = false;
      state.isBuildingRunning = false;
    }
  }

  function renderScamResult(data) {
    const level = data.level || '안전';
    const reasons = data.reasons || [];
    const signals = data.signals || [];
    let levelLabel, levelClass, isDanger;
    if (level === '위험' || level === 'danger') { levelLabel = '🚨 위험'; levelClass = 'scam-level-danger'; isDanger = true; }
    else if (level === '주의' || level === 'caution') { levelLabel = '⚠️ 주의'; levelClass = 'scam-level-caution'; isDanger = false; }
    else { levelLabel = '✅ 뚜렷한 사기 신호는 없어요'; levelClass = 'scam-level-safe'; isDanger = false; }

    chatMessages.innerHTML = '';
    const msg = document.createElement('div');
    msg.className = 'chat-message assistant';
    msg.id = 'resultBubble';
    msg.innerHTML = `
      <div class="scam-result-card">
        <div class="scam-result-level ${levelClass}">${levelLabel}</div>
        ${reasons.length ? `<div class="scam-reasons-title">확인된 이유</div><div class="scam-reasons-list">${reasons.map(r => '<div class="scam-reason-item">• ' + escHTML(r) + '</div>').join('')}</div>` : ''}
        ${signals.length ? `<div style="margin-top:0.4rem;font-size:0.82rem;color:#888;">발견된 신호: ${escHTML(signals.join(', '))}</div>` : ''}
        <div class="scam-result-actions">
          ${isDanger ? '<a class="qr-btn scam-112-btn" href="tel:112">112에 전화하기</a>' : ''}
          <button class="qr-btn" id="scamAnotherBtn">다른 문자 확인하기</button>
          <button class="qr-btn" id="scamResetBtn">처음으로</button>
        </div>
        ${!isDanger ? '<div style="margin-top:0.5rem;font-size:0.78rem;color:#888;border-top:1px solid #eee;padding-top:0.4rem;">그래도 돈이나 개인정보를 요구하면 112에 확인하세요.</div>' : ''}
      </div>
    `;
    chatMessages.appendChild(msg);
    scrollToResult();
    highlightResult();
    chatInput.disabled = true; sendBtn.disabled = true;
    document.getElementById('scamAnotherBtn').addEventListener('click', showScamPasteScreen);
    document.getElementById('scamResetBtn').addEventListener('click', () => {
      resetForNewRequest();
      buildWelcome();
      pushHistory('welcome');
      updateInputBarVisibility();
      chatInput.focus();
    });
  }

  function wireExampleButtons() {
    $$('.qr-btn').forEach(function(btn) {
      if (btn.dataset.prompt) {
        btn.addEventListener('click', function() {
          if (state.isProcessing) return;
          state.userMessage = btn.dataset.prompt;
          addMsg('user', 'text', btn.dataset.prompt);
          doClarify(undefined, undefined);
        });
      } else if (btn.classList.contains('scam-check-btn')) {
        btn.addEventListener('click', showScamPasteScreen);
      }
    });
  }
  wireExampleButtons();
  initVoice();
  // 로고 버튼
  const logoBtn = document.querySelector('.logo-btn');
  if (logoBtn) {
    logoBtn.addEventListener('click', function() {
      if (state.isProcessing) {
        if (!confirm('작성 중인 내용이 사라져요. 처음으로 갈까요?')) return;
      }
      resetForNewRequest();
      chatInput.placeholder = '무엇을 도와드릴까요?';
    });
  }
  chatInput.focus();
  buildWelcome();
})();
