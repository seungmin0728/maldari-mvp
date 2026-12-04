# 말다리 (Mal-dari)

AI를 처음 쓰거나 어떻게 물어야 할지 모르는 사람 누구나, 평소 말투로 부탁하면 AI가 빠진 정보를 보기 버튼으로 되묻고, 답을 모아 AI가 잘 알아듣는 요청문을 완성한 뒤 결과까지 만들어 주는 모바일 웹 서비스입니다.

**지원 기능:** 텍스트 파일(.txt, .csv, .json, .md, .py 등) 첨부 가능. 사진 이미지는 현재 Solar Pro 4가 지원하지 않아 분석할 수 없습니다.

## 실행 방법

```bash
# 1. 가상환경 생성 및 활성화 (선택)
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 2. 의존성 설치
pip install -r requirements.txt

# 3. .env 파일에 Upstage API 키 설정
cp .env.example .env
# .env 파일을 열어서 UPSTAGE_API_KEY=***에 실제 키를 입력

# 4. 서버 실행
python server.py
# 또는: uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

서버는 `http://localhost:8000`에서 실행됩니다. 모바일 기기에서 테스트하려면 같은 네트워크에서 `http://<서버IP>:8000`으로 접속하세요.

## 점검

```bash
python tests/smoke_test.py
```

## API 엔드포인트

### POST /api/clarify — 되묻기
사용자의 요청을 분석하고 빠진 정보가 있으면 최대 3개의 질문을 반환합니다.

**요청:**
```json
{"user_message": "문자열"}
```

**응답:**
```json
{
  "questions": [
    {
      "question": "질문 (쉬운 존댓말, 20자 이내)",
      "options": ["보기1", "보기2", "보기3", "보기4"],
      "has_write_option": true
    }
  ],
  "summary": "~하시려는 거죠? (확인 문장)",
  "caution": "건강"|"법률"|"금융"|"없음",
  "refused": false
}
```

- `questions`가 빈 배열이면 정보가 충분한 상태입니다.
- `refused`가 `true`이면 요청을 수행할 수 없습니다 (사칭, 협박, 거짓 후기, 불법 행위 등).
- `caution`이 "없음"이 아니면 결과 화면에 전문가 확인 안내가 표시됩니다.
- **파일 첨부:** 텍스트 파일 내용을 `user_message`에 포함해 전송하면 AI가 파일 내용을 참고합니다. (프론트엔드에서 파일 내용을 메시지 앞에 붙여 전송)

### POST /api/build — 요청문 만들기
사용자의 원래 요청과 답변을 모아 AI가 잘 알아듣는 요청문으로 재구성합니다.

**요청:**
```json
{
  "user_message": "원래 요청",
  "answers": [
    {"question": "질문 내용", "answer": "답변 내용"},
    {"question": "질문 내용", "answer": "잘 모르겠어요"}
  ]
}
```

**응답:**
```json
{
  "title": "10자 이내 제목",
  "refined_prompt": "[역할] [상황] [목표] [꼭 넣을 내용] [분량과 말투] [지켜야 할 점] [출력 형식] 순서의 요청문"
}
```

### POST /api/run — 결과 만들기
요청문을 실행하여 결과물을 생성합니다.

**요청:**
```json
{"refined_prompt": "빌드된 요청문"}
```

**응답:**
```json
{
  "result": "쉬운 한국어 결과물 (마크다운/이모지 없음)",
  "display_prompt": "AI에게 이렇게 부탁했어요 칸에 보일 요약"
}
```

- 결과에 `○○`가 있으면 끝에 "○○ 부분은 직접 채워 주세요."가 붙습니다.
- 건강·법률·금융 관련이면 "중요한 결정 전에는 꼭 전문가에게 확인하세요"가 포함됩니다.

### POST /api/fix — 요청문 고치기
요청문을 수정하고 바로 실행까지 합니다.

**요청:**
```json
{
  "refined_prompt": "현재 요청문",
  "last_result": "이전 결과",
  "fix_type": "더 짧게"|"더 길게"|"더 다정하게"|"더 쉬운 말로"|"더 격식 있게"|"다시 써 줘"
}
```

**응답:**
```json
{
  "refined_prompt": "고친 요청문",
  "result": "새 결과"
}
```

- "더 짧게": 약 절반 분량
- "더 길게": 약 1.5배 분량

## 개인정보 처리

서버는 Upstage로 요청을 보내기 전에 다음 개인정보를 감지하여 이름표로 가립니다:
- 주민등록번호: `[주민등록번호]`
- 휴대전화번호: `[전화번호]`
- 계좌·카드번호(숫자 10자리 이상): `[계좌번호]`

하이픈이나 띄어쓰기가 없는 형태도 감지합니다. 날짜(예: 2026-11-24)는 가리지 않습니다.

## 기술 스택

- **프론트엔드:** HTML, CSS, JavaScript (모바일 웹 단일 페이지)
- **백엔드:** Python FastAPI
- **AI:** Upstage Solar Pro 4 (https://api.upstage.ai/v1/chat/completions)

## 라이선스

이 프로젝트는 상용 이용이 가능합니다.
