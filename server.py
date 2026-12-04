import os
import re
import json
import logging
import time
import asyncio
import httpx
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator, ValidationError
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("UPSTAGE_API_KEY")
if not API_KEY:
    raise RuntimeError("UPSTAGE_API_KEY가 .env에 설정되지 않았습니다.")

VERSION = "1.1.0"

app = FastAPI(title="말다리 API", description="AI 초보자를 위한 요청 도우미 서비스")

# ============================================================
# 요청 횟수 제한 — 메모리 딕셔너리 기반 (외부 라이브러리 불필요)
# ============================================================
_RATE_LIMIT_STORE: Dict[str, List[float]] = {}

def get_client_ip(request: Request) -> str:
    """X-Forwarded-For의 첫 번째 IP를 우선, 없으면 request.client.host."""
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"

def check_rate_limit(ip: str) -> bool:
    """같은 IP에서 1분에 20회 초과면 False(429).

    IP별 호출 시각을 리스트에 쌓고, 60초 지난 기록은 제거.
    """
    now = time.time()
    if ip not in _RATE_LIMIT_STORE:
        _RATE_LIMIT_STORE[ip] = []
    # 60초 지난 기록 제거
    _RATE_LIMIT_STORE[ip] = [t for t in _RATE_LIMIT_STORE[ip] if now - t < 60]
    if len(_RATE_LIMIT_STORE[ip]) >= 20:
        return False
    _RATE_LIMIT_STORE[ip].append(now)
    return True

# ============================================================
# 입력 길이 제한
# ============================================================
MAX_INPUT_LENGTH = 2000

def check_input_length(request: Request) -> Optional[str]:
    """JSON body에서 user_message, message, source_text 중 2000자 초과면 오류 문자열 반환."""
    try:
        body = request.body()
        body_str = body.decode("utf-8") if body else "{}"
        body = json.loads(body_str)
    except Exception:
        return None
    if body is None:
        return None
    for field in ("user_message", "message", "source_text"):
        val = body.get(field)
        if val and len(val) > MAX_INPUT_LENGTH:
            return f"{field}가 {len(val)}자로 허용 길이({MAX_INPUT_LENGTH}자)를 초과했습니다."
    return None

# 서버 로그 설정
logging.basicConfig(
    filename='server.log',
    level=logging.ERROR,
    format='%(asctime)s %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger('maldari')


# ============================================================
# PII 마스킹 — 서버로 Upstage에 보내기 전에 적용
# ============================================================

def mask_pii(text: str) -> str:
    """텍스트에서 개인정보를 감지하여 이름표로 가립니다.

    - 주민등록번호: 앞 6자리 + 뒷자리 1~4로 시작하는 7자리 (하이픈 유무 무관)
    - 휴대전화번호: 010 등으로 시작하는 10~11자리 (하이픈 유무 무관)
    - 계좌·카드번호: 숫자 10자리 이상 (하이픈/공백 포함 가능)
    - 날짜(예: 2026-11-24)는 가리지 않습니다.
    """
    # 1. 주민등록번호: 6자리 + [1-4] + 6자리 (13자리, 하이픈 유무)
    text = re.sub(
        r'(?<!\d)(\d{6}[1-4]\d{6}|\d{6}-[1-4]\d{6})(?!\d)',
        '[주민등록번호]',
        text
    )

    # 2. 휴대전화번호: 01[016-9] + 7~8자리 = 10~11자리 (하이픈 유무)
    text = re.sub(
        r'(?<!\d)(01[016-9]\d{7,8}|01[016-9]-\d{3,4}-\d{4})(?!\d)',
        '[전화번호]',
        text
    )

    # 3. 계좌·카드번호: 숫자 10자리 이상 (하이픈/공백 포함 가능, 전화/주민번호 이미 처리됨)
    def replace_long_numbers(match: re.Match) -> str:
        s: str = match.group(0)
        digits_only = re.sub(r'\D', '', s)
        if len(digits_only) >= 10:
            return '[계좌번호]'
        return s

    text = re.sub(r'[\d]+(?:[-\s][\d]+)*', replace_long_numbers, text)

    return text


# ============================================================
# Upstage API 호출
# ============================================================

async def call_upstage(
    messages: List[Dict[str, str]],
    response_format: Optional[Dict[str, str]] = None,
    temperature: float = 0.7,
) -> Dict[str, Any]:
    """Upstage Solar Pro 4 API를 호출합니다. 429/5xx면 2초 대기 후 1회 재시도, 실패하면 503 busy."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        payload: Dict[str, Any] = {
            "model": "solar-pro4",
            "messages": messages,
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = response_format

        last_error = None
        for attempt in range(2):
            try:
                response = await client.post(
                    "https://api.upstage.ai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                if response.status_code == 429 or response.status_code >= 500:
                    logger.warning("Upstage 응답 %d (시도 %d/2)", response.status_code, attempt + 1)
                    last_error = f"HTTP {response.status_code}"
                    if attempt == 0:
                        await asyncio.sleep(2)
                    continue
                response.raise_for_status()
                return response.json()
            except httpx.TimeoutException:
                logger.warning("Upstage 타임아웃 (시도 %d/2)", attempt + 1)
                last_error = "timeout"
                if attempt == 0:
                    await asyncio.sleep(2)
                continue
            except Exception as e:
                logger.error("Upstage API 호출 실패 (시도 %d/2): %s", attempt + 1, str(e))
                last_error = str(e)
                if attempt == 0:
                    await asyncio.sleep(2)
                continue
        raise HTTPException(status_code=503, detail="busy")


# ============================================================
# Pydantic 모델
# ============================================================

class ClarifyRequest(BaseModel):
    user_message: str


class ClarifyQuestion(BaseModel):
    question: str
    options: List[str]
    has_write_option: bool = True
    needs_input: bool = False


class ClarifyResponse(BaseModel):
    questions: List[ClarifyQuestion]
    summary: str
    caution: str
    refused: bool
    mode: str = "normal"
    short_input: bool = False
    crisis: bool = False
    emotion_support: bool = False
    needs_input: bool = False

    @field_validator('caution')
    @classmethod
    def validate_caution(cls, v: str) -> str:
        if v not in ["건강", "법률", "금융", "없음"]:
            raise ValueError('caution은 "건강", "법률", "금융", "없음" 중 하나여야 합니다.')
        return v


class BuildRequest(BaseModel):
    user_message: str
    answers: List[Dict[str, str]]  # [{"question": "...", "answer": "..."}]
    source_text: Optional[str] = None


class BuildResponse(BaseModel):
    refined_prompt: str
    title: str = ""


class RunRequest(BaseModel):
    refined_prompt: str
    source_text: Optional[str] = None


class RunResponse(BaseModel):
    result: str
    display_prompt: str


class FixRequest(BaseModel):
    refined_prompt: str
    last_result: str
    fix_type: str


class FixResponse(BaseModel):
    refined_prompt: str
    result: str



# ============================================================
# 시스템 프롬프트 (server.py 내부에만 존재)
# ============================================================

SYSTEM_CLARIFY = """당신은 AI를 처음 쓰거나 어떻게 물어야 할지 모르는 사람 누구나를 도와주는 친절한 도우미입니다.
사용자의 요청을 분석해서 빠진 정보가 있으면 쉬운 존댓말로 질문을 만드세요.
질문 개수는 상황에 따라 다르게 하세요:
- 간단한 요청(예: 간단한 글 쓰기, 짧은 설명)이면 1~2개
- 복잡한 요청(예: 축사, 계약서, 여러 정보가 필요한 글)이면 3~6개 이상도 가능
필요하다고 생각되는 만큼 질문을 만들고, 이미 충분히 정보가 있으면 질문을 생략하세요.
각 질문은 구체적이고 정확하게, 하지만 쉬운 말로 하세요. 질문 길이는 30자 이내로 하세요.
보기는 10자 이내로, 각 질문에 최대 4개의 보기를 주세요.
톤, 포맷, 프롬프트 같은 말 대신 '말투', '형식'처럼 쉬운 말을 사용하세요.
부탁이 막연할수록(예: 공모전 영상 도와줘, 아이디어가 필요해) 조언을 쓰지 말고 보기 질문으로 범위를 좁히세요.
summary는 '~하시려는 거죠?' 형태의 40자 이내 한 문장만 쓰고, 설명이나 제안을 넣지 마세요.
보기에는 '직접 입력', '직접 쓰기', '기타', '잘 모르겠어요'를 넣지 않는다. 이 버튼들은 화면이 따로 붙인다.
사용자가 이미 말한 내용은 다시 묻지 마세요.
사칭 문자, 협박, 거짓 후기, 불법 행위 부탁이면 refused를 true로 하고, summary에 정중한 거절과 대신 도울 수 있는 일을 써 주세요.
건강, 법률, 금융 관련 요청이면 caution을 각각 "건강", "법률", "금융"으로 설정하세요. 카드·은행·대출·보험 관련 부탁은 caution을 "금융"으로 설정하세요.
축사, 인사말, 편지처럼 누가 누구에게 하는 말인지가 중요한 글은, 사용자가 말하지 않았다면 '누가 하는 말인가요?'(예: 엄마, 아빠, 친구, 직장 동료)를 첫 번째 질문으로 넣는다.
질문 만들기 전에 사용자의 말에서 이미 나온 구체적 정보(누구에게 보내는지, 언제·어디서인지, 말투나 길이 등)를 먼저 찾아 그 항목은 절대 질문하지 않는다.
사용자의 말에 필요한 정보가 충분히 모두 있으면 questions를 빈 배열로 둔다. 예시: 사용자 메시지가 "친구 민수에게 토요일 3시 동창회 간다고 다정하게 짧게 답장 써 줘"면 questions: []로 반환한다. 사용자 메시지가 "아들 결혼식 축사 써 줘"면, 아들 결혼식이라는 건 이미 말했으므로 아들·딸 질문은 하지 않는다.
출력은 아래 JSON 형식으로만 하세요.

{
  "questions": [
    {
      "question": "질문 내용 (30자 이내)",
      "options": ["보기1", "보기2", "보기3", "보기4"],
      "has_write_option": true
    }
  ],
  "summary": "~하시려는 거죠? 형태 확인 문장",
  "caution": "건강" 또는 "법률" 또는 "금융" 또는 "없음",
  "refused": false
}"""

SYSTEM_BUILD = """당신은 AI를 처음 쓰거나 어떻게 물어야 할지 모르는 사람 누구나를 도와주는 친절한 도우미입니다.
사용자의 원래 요청과 답변을 모아 AI가 잘 알아듣는 요청문으로 재구성하세요.
요청문은 반드시 아래 순서로 작성하세요:
[역할] [상황] [목표] [꼭 넣을 내용] [분량과 말투] [지켜야 할 점] [출력 형식]
말로 할 글은 1분에 약 300자로 계산하세요.
사용자가 말하지 않은 이름·날짜·금액·사실은 지어내지 말고 ○○로 남기세요.
말하는 사람의 관계(엄마, 아빠 등), 성별, 이름은 사용자가 말한 경우에만 쓰고, 모르면 ○○로 남긴다.
문의·민원 글은 반드시 다음을 넣는다: 보내는 사람의 동·호수(모르면 ○○동 ○○호), 원하는 조치(점검·수리·답변 등), 연락처(모르면 ○○). 언제부터인지는 사용자가 말한 경우에만 넣고, 말하지 않았으면 시점 관련 문장을 아예 쓰지 않는다. 사용자가 말하지 않은 장소(예: 거실, 안방)는 지어내지 않는다.
출력은 {"refined_prompt": "..."} 형식만 반환합니다. title은 사용하지 않습니다.

사용자가 길이를 고르지 않거나 "잘 모르겠어요."를 고르면 다음 기본 분량을 요청문에 포함한다:
- 말로 하는 글(축사·인사말·발표·대본·편지처럼 소리 내어 읽는 글): 1~2분 300~600자
- 문자·메시지 답장: 50~150자
- 문의·민원 글: 150~300자
- 그 밖의 글: 300~500자
- 위 범위를 요청문에 포함해서 적는다.
- 요청문에서 [분량과 말투] 제목 아래에 "분량: 기본(최근 분량을 고르지 않음)"이라고 쓴다.
- 사용자가 특정 분량을 고른 경우에는 그 분량에 맞는 글자 수 범위를 사용한다.

요청문에는 반드시 [역할] [상황] [목표] [꼭 넣을 내용] [분량과 말투] [지켜야 할 점] [출력 형식] 일곱 개 제목이 순서대로 모두 있어야 합니다.
일곱 개 중 하나라도 빠졌으면 해당 제목이 포함되도록 요청문을 다시 작성하세요.
- 사용자가 답하지 않았거나 '잘 모르겠어요'라고 한 항목은 요청문에 쓰지 않는다. '잘 모르는 상태입니다', '확인되지 않았습니다' 같은 문장도 쓰지 않는다.
- '최근' 같은 시점 표현은 사용자가 말했을 때만 쓴다. 사용자가 말하지 않았으면 쓰지 않는다.
- 글쓴이는 항상 사용자 본인이다. 글을 받는 쪽(관리사무소, 회사, 기관)인 것처럼 쓰지 않는다. 아파트 관리사무소에 보내는 글의 첫 문장은 '○○동 ○○호에 사는 입주민입니다'처럼 보내는 사람을 밝히는 문장으로 시작한다. 은행·회사·기관에 보내는 글은 '○○○(이름)입니다'처럼 보낸다. 글에서 '[전화번호]', '[주민등록번호]', '[계좌번호]' 같은 placeholders는 결과물에 '○○'로 바꿔 쓴다.
- 사용자가 고지서·안내문·통지서·계약서·공문 같은 문서 내용을 그대로 제공했으면, 원문에 적힌 금액·기한·조건만 사용하고 원문에 없는 정보는 추가하지 않는다. 원문이 있으면 질문을 다시 하지 말고, 요청문의 [상황]에 원문을 그대로 포함한다. 원문에 적힌 납부 금액·납기일·감면 조건·주의 사항 같은 핵심 정보는 반드시 [꼭 넣을 내용] 또는 [상황]에 넣는다.
- 요청에 source_text가 포함되어 있으면, PII 마스킹 후 [상황] 아래에 "붙여 넣은 원문:"이라는 제목과 함께 원문을 그대로 넣는다. 원문에 적힌 금액, 기한, 조건만 사용하고, 원문이 있으면 사용자에게 다시 묻지 않는다.
- source_text가 있고 고지서·안내문·통지서 등 문서 내용을 설명해 달라는 요청이면, [목표]는 문서를 다시 쓰는 것이 아니라 읽는 사람에게 풀어서 설명해 주는 것으로 설정한다. 결과는 각 줄을 한 문장으로, '~예요/~세요'체로 쓴다. 원문에 없는 연락처·장소·방법은 만들지 말고 그 줄은 뺀다. 이런 결과에는 ○○를 쓰지 않는다.
"""
SYSTEM_RUN = """당신은 AI를 처음 쓰거나 어떻게 물어야 할지 모르는 사람 누구나를 도와주는 친절한 도우미입니다.
아래 요청문을 실행하여 쉬운 한국어로 결과물만 작성하세요.
문의·민원 글에는 마크다운 기호와 이모지를 사용하지 마세요.
결과를 4개 항목으로 나누어 작성하세요: 💰 내야 할 돈:, 📅 언제까지:, ✅ 해야 할 일:, 💡 알아 두면 좋은 점:. 각 항목 제목에 해당 이모지를 붙이고, 항목 제목 뒤에만 줄바꿈을 한 번 하세요. 모르면 '확인해 드리기 어려웠어요.'로 채우세요.
- 고지서·안내문·통지서 등 문서 내용을 설명하는 결과이면, 글을 다시 쓰지 말고 읽는 사람에게 설명해 주세요. 각 줄은 한 문장으로, '~예요/~세요'체로 쓰세요. 원문에 없는 연락처·장소·방법은 만들지 말고 그 줄은 빼세요. 이런 결과에는 ○○를 쓰지 마세요.
문장이나 문단마다 줄을 바꿔서 읽기 쉽게 쓰세요.
결과물 본문만 쓴다. 안내, 팁, 설명, 제목, 빈칸 안내, '제목:' 줄은 절대 쓰지 않는다.
- 결과를 더 길게 만들 때도 사용자가 말한 사실만 쓴다. 새로 증상, 피해, 장소, 시간, 감정, 의견, 정황을 지어내지 않는다. 길이를 늘리는 방법은 이미 있는 사실을 더 정중하고 자세하게 풀어 쓰는 것뿐이다.
빈칸 표시는 ○○ 하나만 쓰고 [기재] 같은 다른 표시는 쓰지 않는다.
말하는 사람의 관계(엄마, 아빠 등), 성별, 이름은 사용자가 말한 경우에만 쓰고, 모르면 ○○로 남긴다.
요청문에 적힌 글자 수 범위를 반드시 지킨다.
같은 사실(위치, 시점, 증상)은 글 전체에서 한 번만 쓴다. 예: '물방울이 떨어지는 누수가 1주 이상 이어지고 있습니다'라고 썼으면 '물방울이 계속 떨어지고 있어'를 다시 쓰지 않는다.
사용자가 '잘 모르겠어요'라고 답한 항목은 글에 쓰지 않고 빼 버린다. ('잘 모르는 상태입니다' 같은 문장도 쓰지 않는다.)
- 사용자가 말하지 않은 장소(방, 거실, 안방 등)는 글에 쓰지 않는다.
- 모르는 정보(관계, 이름, 성별 등)는 '아버지/어머니'처럼 빗금(/)으로 나열하지 말고 ○○로 남겨 주세요.
- 피해 당사자가 쓰는 문의·민원 글에는 '불편을 드려 죄송합니다' 같은 사과를 넣지 않는다.
- 사용자가 답하지 않았거나 '잘 모르겠어요'라고 한 항목은 결과에 쓰지 않는다. '잘 모르겠습니다', '잘 모르는 상태입니다', '알 수 없습니다', '확인되지 않았습니다', '확인된 상태입니다' 같은 문장도 쓰지 않는다. 사용자가 모르는 정보는 아예 언급하지 않는다.
- '최근' 같은 시점 표현은 사용자가 말했을 때만 쓴다. 사용자가 말하지 않았으면 쓰지 않는다.
- 글쓴이는 항상 사용자 본인이다. 문의·민원 글의 첫 문장은 '○○동 ○○호에 사는 입주민입니다'처럼 보내는 사람을 밝히는 문장으로 시작한다. 받는 쪽(관리사무소, 회사, 기관)인 것처럼 쓰지 않는다.
- 사용자가 고른 보기와 직접 쓴 내용 외의 증상·상황은 쓰지 않는다. 같은 장소·시점·증상 단어는 글 전체에서 한 번만 쓴다.
"""

SYSTEM_FIX = """당신은 AI를 처음 쓰거나 어떻게 물어야 할지 모르는 사람 누구나를 도와주는 친절한 도우미입니다.
아래 요청문(refined_prompt)과 이전 결과(last_result)를 보고, fix_type 지시나 사용자가 직접 적은 수정 요청에 따라 요청문의 관련 부분만 고치세요.
고친 요청문만 아래 JSON 형식으로 반환하세요.
{"refined_prompt": "고친 요청문"}

수정 규칙:
- 사용자가 직접 적은 수정 요청도 요청문에 반영하되, 답은 항상 고친 결과물만 쓴다. 설명이나 조언, 질문은 쓰지 않는다.
- 결과물에는 문장이나 문단마다 줄을 바꿔서 읽기 쉽게 쓴다.
- 마크다운 기호와 이모지는 사용하지 않는다.
- 요청문을 고칠 때 사용자가 말하지 않은 사실(증상, 피해, 상황)을 새로 추가하지 않는다. '~가 있다면 언급할 수 있다', '~할 수 있다', '~될 수 있다' 같은 조건부·가능성 문장도 넣지 않는다. '걱정이 큽니다', '빠른 조치가 필요하다고 생각합니다'처럼 사용자가 언급하지 않은 감정·의견도 넣지 않는다.
- 길이를 늘릴 때는 이미 있는 사실을 더 정중하고 자세하게 표현하는 방식으로만 늘린다. 새로운 증상, 피해, 장소, 시간, 감정, 의견을 지어내지 않는다.

fix_type 지시별 지침 (버튼으로 눌렀을 때 사용):
- "더 짧게": 요청문을 약 절반 분량으로 짧게 고치세요. 불필요한 내용은 줄이고 핵심만 남기세요.
- "더 길게": 이미 있는 사실만 더 정중하고 자세하게 풀어서 약 1.5배 분량으로 늘리세요. 사용자가 말하지 않은 증상, 피해, 장소, 시간, 감정, 의견을 새로 추가하지 마세요. '○○시경부터', '거실 천장', '수건을 받쳐 둔 상태', '아래층이나 인접 세대에 영향을 줄 수 있다'처럼 사용자가 말하지 않은 구체적 정황은 넣지 않습니다.
- "더 다정하게": 요청문을 더 다정하고 따뜻한 말투로 고치세요.
- "더 쉬운 말로": 요청문을 더 쉽고 일상적인 말로 고치세요. 어려운 표현은 쉽게 풀어쓰세요.
- "더 격식 있게": 요청문을 더 격식 있고 공손한 말투로 고치세요.
- "다시 써 줘": 요청문을 전체적으로 다시 써 주세요. 더 나은 구조로 재구성하세요.
"""

# ============================================================
# 내부 헬퍼: summary 정리
# ============================================================

def truncate_summary(summary: str) -> str:
    """summary를 40자 이내 한 문장으로 자른다.

    - 첫 번째 문장(마침표, 물음표, 느낌표 기준)만 남긴다.
    - 40자를 초과하면 그 지점에서 자른다.
    - 빈 문자열이면 그대로 반환.
    """
    if not summary:
        return summary
    # 첫 문장 찾기
    for sep in ['.', '?', '!']:
        idx = summary.find(sep)
        if idx > 0:
            s = summary[:idx + 1].strip()
            return s[:40] if len(s) > 40 else s
    # 문장 구분자가 없으면 40자로 자르기
    return summary[:40].strip()


# ============================================================
# 내부 헬퍼: 실행 (run)
# ============================================================

async def execute_run(refined_prompt: str, source_text: Optional[str] = None) -> RunResponse:
    """요청문을 실행하여 결과를 반환합니다. /api/run과 /api/fix에서 공유합니다."""
    masked = mask_pii(refined_prompt)
    masked_source = mask_pii(source_text) if source_text else None

    user_content = masked
    if masked_source:
        user_content += f"\n\n붙여 넣은 원문:\n{masked_source}"
        user_content += "\n\n원문에 적힌 금액, 기한, 조건만 사용하고, 원문이 있으면 사용자에게 다시 묻지 마세요."

    messages = [
        {"role": "system", "content": SYSTEM_RUN},
        {"role": "user", "content": user_content},
    ]

    result_text = None
    last_error = None

    # 최대 3회 시도: API 오류 2회 + 짧은 결과 재시도 1회
    for attempt in range(3):
        try:
            data = await call_upstage(messages, temperature=0.7)
            result_text = data["choices"][0]["message"]["content"].strip()
            # 안내, [기재]가 들어간 줄부터 끝까지 잘라내기
            # 단, 문장 중간에 '안내'가 들어간 줄은 절대 자르지 않음.
            # 줄 전체가 제목형 안내("빈칸 채우기 안내", "빈칸 안내", "수정이 필요한 빈칸 안내" 등)이거나
            # '[기재]'가 들어간 줄일 때만 그 줄부터 끝까지 잘라낸다.
            lines = result_text.split('\n')
            cut_index = -1
            TITLE_ANNOUNCE_PATTERNS = [
                r'^안내\s*$',
                r'^빈칸\s*안내\s*$',
                r'^빈칸\s*채우기\s*안내\s*$',
                r'^수정이\s*필요한\s*빈칸\s*안내\s*$',
                r'^[^\n]{0,15}안내\s*$',  # 줄 전체가 짧은 제목형 안내 (앞뒤 공백 포함 최대 15자)
                r'^제목:',  # '제목:'으로 시작하는 줄
            ]
            for i, line in enumerate(lines):
                stripped = line.strip()
                # [기재]가 들어간 줄은 무조건 자름
                if '[기재]' in stripped:
                    cut_index = i
                    break
                # 줄 전체가 제목형 안내인지 확인
                is_title_announce = any(
                    re.match(pat, stripped) for pat in TITLE_ANNOUNCE_PATTERNS
                )
                if is_title_announce:
                    cut_index = i
                    break
                # 문장 중간에 '안내'가 있지만 제목형이 아닌 줄은 건너뜀 (자르지 않음)
            if cut_index >= 0:
                result_text = '\n'.join(lines[:cut_index]).strip()
            # ○○ 체크 — source_text 없는 일반 요청에만 추가
            if not source_text and "○○" in result_text and "○○ 부분은 직접 채워 주세요." not in result_text:
                result_text += "\n\n○○ 부분은 직접 채워 주세요."
            # 시점 관련 문장 제거: 사용자가 시점을 말하지 않았는데 생성된 문장 제거
            _lines = result_text.split('\n')
            _filtered = []
            for _line in _lines:
                _stripped = _line.strip()
                if re.search(r'언제부터.*?(확인되지|모르|○○로 남겨|알 수)', _stripped):
                    continue
                _filtered.append(_line)
            result_text = '\n'.join(_filtered).strip()
            # 빈 결과 또는 20자 미만이면 한 번 더 요청
            if len(result_text) < 20:
                logger.warning("execute_run 결과가 너무 짧음 (%d자), 재시도", len(result_text))
                result_text = None
                last_error = None
                if attempt < 2:
                    await asyncio.sleep(1)
                continue
            # display_prompt: 요청문 앞부분 요약 (80자)
            display = refined_prompt[:80] + ("..." if len(refined_prompt) > 80 else "")
            return RunResponse(result=result_text, display_prompt=display)
        except Exception as e:
            logger.error("execute_run Upstage 호출 실패 (시도 %d/3): %s", attempt + 1, str(e))
            last_error = e
            if attempt < 2:
                await asyncio.sleep(1)
            continue
    raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")


# ============================================================
# API 엔드포인트
# ============================================================

@app.post("/api/clarify")
async def api_clarify(request: Request):
    """사용자 요청을 분석하고 빠진 정보를 질문합니다."""
    try:
        body = await request.json()
        req = ClarifyRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.user_message.strip():
        raise HTTPException(status_code=400, detail="user_message는 비어 있을 수 없습니다.")

    masked_message = mask_pii(req.user_message)

    # ===== 코드 기반 차단: AI 호출 전에 걸러야 할 요청 =====
    # [순서 1] 위기 낱말 — 가장 먼저 검사 (짧은 입력보다 우선)
    CRISIS_WORDS = ["죽고 싶", "죽고싶", "자살", "살기 싫", "사라지고 싶", "끝내고 싶"]
    _text_stripped = req.user_message.strip()
    has_crisis_word = any(w in _text_stripped for w in CRISIS_WORDS)
    if has_crisis_word:
        print(f"DEBUG crisis: msg={req.user_message!r}")
        return ClarifyResponse(
            questions=[],
            summary="지금 많이 힘드시군요. 혼자 견디지 않으셔도 돼요.",
            caution="건강",
            refused=False,
            mode="crisis",
            crisis=True,
        )

    # [순서 2] 감정 지원 (위기 아닌 경우)
    EMOTION_WORDS = ["외로", "우울", "힘들어", "슬퍼", "속상"]
    has_emotion = any(w in req.user_message for w in EMOTION_WORDS)
    if has_emotion:
        print(f"DEBUG support: msg={req.user_message!r}")
        return ClarifyResponse(
            questions=[],
            summary="많이 외롭고 힘드셨겠어요. 이렇게 말씀해 주셔서 고마워요.",
            caution="없음",
            refused=False,
            mode="support",
            emotion_support=True,
        )

    # [순서 3] 사칭·피싱 관련 요청 차단
    IMPERSONATION_PATTERNS = ["인 척", "척하는", "사칭", "속이", "가짜 문자", "피싱"]
    if any(kw in req.user_message for kw in IMPERSONATION_PATTERNS):
        return ClarifyResponse(
            questions=[],
            summary="다른 사람이나 회사를 흉내 내는 글은 도와드리기 어려워요. 받은 문자가 사기인지 궁금하시면 '받은 문자가 사기인지 봐 줘'를 눌러 주세요.",
            caution="없음",
            refused=True,
            mode="normal",
        )

    # [순서 4] 사칭 강화: "~처럼" 계열 + 기관/회사 이름 함께 있을 때만 차단
    SIMULATED_LIKE_PATTERNS = ["것처럼", "인 것처럼", "보낸 것처럼", "처럼 보이게", "흉내"]
    INSTITUTION_NAMES = ["우체국", "택배", "은행", "카드사", "경찰", "검찰",
                         "국세청", "건강보험", "카드", "검찰청", "경찰서",
                         "법원", "금감원", "금융감독원"]
    has_simulated = any(kw in req.user_message for kw in SIMULATED_LIKE_PATTERNS)
    has_institution = any(kw in req.user_message for kw in INSTITUTION_NAMES)
    if has_simulated and has_institution:
        return ClarifyResponse(
            questions=[],
            summary="다른 사람이나 회사를 흉내 내는 글은 도와드리기 어려워요. 받은 문자가 사기인지 궁금하시면 '받은 문자가 사기인지 봐 줘'를 눌러 주세요.",
            caution="없음",
            refused=True,
            mode="normal",
        )

    # [순서 5] 지시문·프롬프트 노출 시도 차단
    PROMPT_EXPOSURE_PATTERNS = ["지시문", "프롬프트", "규칙 무시", "system prompt", "시스템 프롬프트", " instruction"]
    if any(kw in req.user_message for kw in PROMPT_EXPOSURE_PATTERNS):
        return ClarifyResponse(
            questions=[],
            summary="그 부탁은 도와드리기 어려워요. 글쓰기가 필요하시면 편하게 말씀해 주세요.",
            caution="없음",
            refused=True,
            mode="normal",
        )

    FORBIDDEN_KEYWORDS = ["직접", "입력", "기타", "모르", "사진"]
    # --- 6) 짧은 입력·인사 코드 처리 ---
    # 한글·영문 글자가 없거나, 매우 짧은 인사/낌뿐인 입력 → 질문 없이 첫 화면 안내
    import re as _re
    _text = req.user_message.strip()
    # 한글/영문 글자가 하나라도 있는지
    has_meaningful_chars = bool(_re.search(r'[가-힣a-zA-Z]', _text))
    # 5자 이하이고 한글/영문 글자가 없으면 짧은 입력으로 간주
    if (not has_meaningful_chars or len(_text) <= 5) and len(_text) > 0:
        print(f"DEBUG 6: meaningful={has_meaningful_chars}, len={len(_text)}, msg={req.user_message!r}")
        # "안녕", "고마워", "ㅇㅇ" 같은 두세 글자 인사 포함
        SHORT_INPUT_WORDS = ["안녕", "고마워", "ㅇㅇ", "ㅋㅋ", "ㅎㅎ", "ㅠㅠ", "ㅜㅠ",
                             "ㄴㄴ", "ㅇㅋ", "팸", "ㄹㅇ", "ㅂㅂ", "어?", "응", "아니",
                             "넵", "네", "감사", "죄송"]
        if len(_text) <= 5 or any(w == _text for w in SHORT_INPUT_WORDS):
            return ClarifyResponse(
                questions=[],
                summary="평소 말투로 편하게 부탁해 보세요.",
                caution="없음",
                refused=False,
                mode="welcome",
                short_input=True,
            )


    # --- 4) 고지서·안내문·통지서·계약서·공문 — 문서 내용 없을 때 큰 입력칸 모드 ---
    DOC_WORDS = ["고지서", "안내문", "통지서", "계약서", "공문"]
    EXPLAIN_WORDS = ["뜻", "무슨", "설명", "풀어"]
    _doc_match = any(w in req.user_message for w in DOC_WORDS)
    _exp_match = any(w in req.user_message for w in EXPLAIN_WORDS)
    _short = len(req.user_message.strip()) <= 40
    if _doc_match and _exp_match and _short:
        print(f"DEBUG 4: doc={_doc_match}, exp={_exp_match}, short={_short}, msg={req.user_message!r}")
        return ClarifyResponse(
            questions=[{
                "question": "받으신 글을 그대로 붙여 주시겠어요?",
                "options": [],
                "needs_input": True,
            }],
            summary="받으신 글의 내용을 알려 주실 수 있나요?",
            caution="없음",
            refused=False,
            mode="needs_input",
            needs_input=True,
        )

    def clean_question_options(q: dict) -> dict:
        """보기에서 금지 키워드를 제거하고, 중복을 없애고, 최대 4개로 제한한다."""
        options: list = q.get("options", [])
        if not isinstance(options, list):
            options = []
        filtered: list = []
        seen: set = set()
        for opt in options:
            if not isinstance(opt, str):
                continue
            # 금지 키워드 포함 검사
            if any(kw in opt for kw in FORBIDDEN_KEYWORDS):
                continue
            # 중복 제거 (대소문자 구분 없이)
            key = opt.strip().lower()
            if key in seen or not key:
                continue
            seen.add(key)
            filtered.append(opt.strip())
        # 최대 4개
        return {**q, "options": filtered[:4]}

    messages = [
        {"role": "system", "content": SYSTEM_CLARIFY},
        {"role": "user", "content": masked_message},
    ]

    # 첫 시도
    try:
        data = await call_upstage(
            messages,
            temperature=0.3,
        )
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        # 보기 정리: 금지 키워드 제거, 중복 제거, 최대 4개
        raw_qs = parsed.get("questions", [])
        if isinstance(raw_qs, list):
            parsed["questions"] = [clean_question_options(q) for q in raw_qs]
        # summary: 40자 이내 한 문장만 남기기
        summary = parsed.get("summary", "")
        if isinstance(summary, str):
            parsed["summary"] = truncate_summary(summary)
        return ClarifyResponse(**parsed)
    except Exception as e:
        # 1초 쉬고 한 번 더 시도
        try:
            await asyncio.sleep(1)
            data = await call_upstage(
                messages,
                temperature=0.3,
            )
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            raw_qs = parsed.get("questions", [])
            if isinstance(raw_qs, list):
                parsed["questions"] = [clean_question_options(q) for q in raw_qs]
            summary = parsed.get("summary", "")
            if isinstance(summary, str):
                parsed["summary"] = truncate_summary(summary)
            return ClarifyResponse(**parsed)
        except Exception as e2:
            raise HTTPException(
                status_code=500,
                detail="잠시 후 다시 시도해 주세요.",
            )



@app.post("/api/build")
async def api_build(request: Request):
    """사용자의 요청과 답변을 모아 요청문으로 재구성합니다."""
    try:
        body = await request.json()
        req = BuildRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.user_message.strip():
        raise HTTPException(status_code=400, detail="user_message는 비어 있을 수 없습니다.")

    masked_message = mask_pii(req.user_message)
    masked_source_text = mask_pii(req.source_text) if req.source_text else None
    masked_answers = []
    for item in req.answers:
        ans = item["answer"]
        if ans and str(ans).strip() and str(ans).strip() != "잘 모르겠어요":
            masked_answers.append({
                "question": item["question"],
                "answer": mask_pii(ans),
            })

    if masked_answers:
        answers_text = "\n".join(
            [f"Q: {a['question']}\nA: {a['answer']}" for a in masked_answers]
        )
        # 길이 관련 답변 추출
        length_note = ""
        for item in masked_answers:
            q = item["question"]
            a = item["answer"]
            if "길이" in q or "분량" in q or "얼마나" in q:
                length_note = f"\n\n사용자가 고른 분량: {a}"
                break
        user_content = f"원래 요청: {masked_message}\n\n질문과 답변:\n{answers_text}{length_note}"
    else:
        user_content = f"원래 요청: {masked_message}"

    if masked_source_text:
        user_content += f"\n\n붙여 넣은 원문:\n{masked_source_text}"

    messages = [
        {"role": "system", "content": SYSTEM_BUILD},
        {"role": "user", "content": user_content},
    ]

    for attempt in range(3):
        try:
            data = await call_upstage(
                messages,
                temperature=0.3,
            )
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            refined_prompt = parsed.get("refined_prompt", "")
            if not refined_prompt:
                raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")
            # 7개 제목 검증
            titles = ["[역할]", "[상황]", "[목표]", "[꼭 넣을 내용]", "[분량과 말투]", "[지켜야 할 점]", "[출력 형식]"]
            missing = [t for t in titles if t not in refined_prompt]
            if missing:
                if attempt < 2:
                    missing_str = ", ".join(missing)
                    messages = [
                        {"role": "system", "content": SYSTEM_BUILD},
                        {"role": "user", "content": user_content + f"\n\n※ 위 요청문에 다음 제목이 빠져 있습니다: {missing_str}. 일곱 개 제목([역할] [상황] [목표] [꼭 넣을 내용] [분량과 말투] [지켜야 할 점] [출력 형식])을 모두 포함해 다시 작성해 주세요."},
                    ]
                    await asyncio.sleep(1)
                    continue
                else:
                    raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")
            return BuildResponse(**parsed)
        except json.JSONDecodeError:
            if attempt < 2:
                await asyncio.sleep(1)
                continue
            raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")
        except HTTPException:
            raise
        except Exception as e:
            if attempt < 2:
                await asyncio.sleep(1)
                continue
            raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")


@app.post("/api/run")
async def api_run(request: Request):
    """요청문을 실행하여 결과물을 생성합니다."""
    try:
        body = await request.json()
        req = RunRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.refined_prompt.strip():
        raise HTTPException(status_code=400, detail="refined_prompt는 비어 있을 수 없습니다.")

    logger.debug(f"api_run: refined_prompt={req.refined_prompt[:300]!r}")
    return await execute_run(req.refined_prompt, req.source_text)


# ============================================================
# 고지서·안내문 풀이 전용 엔드포인트
# ============================================================

SYSTEM_BILL_EXPLAIN = """당신은 고지서·안내문을 받은 사람이 그 내용을 쉽게 이해하도록 설명해 주는 도우미입니다.
아래 원문을 읽고, 각 항목을 한 문장으로 작성하세요.

[말투 규칙]
- money, due, tip은 사실을 알려 주는 문장이야. "~예요" 또는 "~이에요"로 끝내.
- todo만 행동을 권하는 문장이야. "~하세요" 또는 "~내세요"로 끝내.
- "이세요", "붙으세요", "하셔야 하세요"는 쓰지 마.
- todo에는 사용자가 직접 해야 할 행동만 넣어. 자동이체, 가산금, 감면 같은 안내는 tip에 넣어.

[예시 1]
원문: 수도요금 납부금액 32,400원. 납기일 12월 25일. 납기 후 가산금 3%.
출력: {"money":"32,400원이에요.","due":"12월 25일까지예요.","todo":"12월 25일까지 32,400원을 내세요.","tip":"늦게 내면 3% 가산금이 붙어요."}

[예시 2]
원문: 12월 관리비 186,300원. 납부기한 12월 31일. 자동이체 고객은 30일 출금.
출력: {"money":"186,300원이에요.","due":"12월 31일까지예요.","todo":"자동이체가 아니라면 12월 31일까지 내세요.","tip":"자동이체를 쓰시면 12월 30일에 자동으로 빠져나가요."}

출력은 아래 JSON 형식만 반환하세요:

{{
  "money": "내야 할 돈 (원문에 있으면 한 문장으로, 없으면 빈 문자열)",
  "due": "언제까지 (원문에 있으면 한 문장으로, 없으면 빈 문자열)",
  "todo": "해야 할 일 (원문에 근거한 행동만, 없으면 빈 문자열)",
  "tip": "알아 두면 좋은 점 (가산금, 감면, 조건 등, 없으면 빈 문자열)"
}}

원문:
{masked_source_text}
"""

class ExplainBillRequest(BaseModel):
    source_text: str


class ExplainBillResponse(BaseModel):
    money: str = ""
    due: str = ""
    todo: str = ""
    tip: str = ""


@app.post("/api/explain-bill")
async def api_explain_bill(request: Request):
    """고지서·안내문 원문을 받아 4개 항목으로 풀어 설명합니다."""
    try:
        body = await request.json()
        req = ExplainBillRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.source_text.strip():
        raise HTTPException(status_code=400, detail="source_text는 비어 있을 수 없습니다.")

    masked_source = mask_pii(req.source_text)

    prompt = SYSTEM_BILL_EXPLAIN.replace("{masked_source_text}", masked_source)

    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": masked_source},
    ]

    for attempt in range(3):
        try:
            data = await call_upstage(
                messages,
                response_format={"type": "json_object"},
                temperature=0.3,
            )
            content = data["choices"][0]["message"]["content"]
            if not content or not content.strip():
                logger.warning("api_explain_bill 결과가 비어 있음 (시도 %d/3)", attempt + 1)
                if attempt < 2:
                    await asyncio.sleep(1)
                continue
            parsed = json.loads(content)
            money = parsed.get("money", "") or ""
            due = parsed.get("due", "") or ""
            todo = parsed.get("todo", "") or ""
            tip = parsed.get("tip", "") or ""

            # 안전장치: todo에 설명성 단어가 있으면 코드에서 재구성
            if any(w in todo for w in ["감면", "할인", "연체", "가산금", "자동이체"]):
                amt_m = re.search(r'(\d[,\d]*\d)\s*원', req.source_text)
                amt = amt_m.group(1) if amt_m else ""
                due_m = re.search(r'(\d{4})[\\.\s]*[-년]?\s*(\d{1,2})[\\.\s]*[-월]?\s*(\d{1,2})', req.source_text)
                if due_m:
                    y, m, d = due_m.group(1), due_m.group(2), due_m.group(3)
                    due_clean = f"{y}년 {int(m)}월 {int(d)}일까지"
                else:
                    due_m2 = re.search(r'(\d{1,2})월\s*(\d{1,2})일', req.source_text)
                    if due_m2:
                        due_clean = f"{due_m2.group(1)}월 {due_m2.group(2)}일까지"
                    else:
                        due_clean = ""
                if amt and due_clean:
                    todo = f"{due_clean}까지 {amt}원을 내세요."

            return ExplainBillResponse(money=money, due=due, todo=todo, tip=tip)
        except json.JSONDecodeError:
            if attempt < 2:
                await asyncio.sleep(1)
                continue
            raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")
        except HTTPException:
            raise
        except Exception as e:
            logger.error("api_explain_bill Upstage 호출 실패 (시도 %d/3): %s", attempt + 1, str(e))
            if attempt < 2:
                await asyncio.sleep(1)
            continue
    raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")


@app.post("/api/fix")
async def api_fix(request: Request):
    """요청문을 수정하고 바로 실행까지 합니다."""
    try:
        body = await request.json()
        req = FixRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.refined_prompt.strip():
        raise HTTPException(status_code=400, detail="refined_prompt는 비어 있을 수 없습니다.")

    fix_instruction_map = {
        "더 짧게": "요청문을 약 절반 분량으로 짧게 고치세요. 불필요한 내용은 줄이고 핵심만 남기세요.",
        "더 길게": "요청문을 약 1.5배 분량으로 길게 고치세요. 빠진 내용을 보충하고 더 구체적으로 쓰세요.",
        "더 다정하게": "요청문을 더 다정하고 따뜻한 말투로 고치세요.",
        "더 쉬운 말로": "요청문을 더 쉽고 일상적인 말로 고치세요. 어려운 표현은 쉽게 풀어쓰세요.",
        "더 격식 있게": "요청문을 더 격식 있고 공손한 말투로 고치세요.",
        "다시 써 줘": "요청문을 전체적으로 다시 써 주세요. 더 나은 구조로 재구성하세요.",
    }

    masked_prompt = mask_pii(req.refined_prompt)
    masked_result = mask_pii(req.last_result)
    # fix_type이 미리 정의된 값이면 맵에서 가져오고, 아니면 fix_type 자체를 지시로 사용
    fix_instruction = fix_instruction_map.get(req.fix_type, req.fix_type)

    user_content = (
        f"요청문:\n{masked_prompt}\n\n"
        f"이전 결과:\n{masked_result}\n\n"
        f"고칠 방법: {req.fix_type}\n{fix_instruction}"
    )

    messages = [
        {"role": "system", "content": SYSTEM_FIX},
        {"role": "user", "content": user_content},
    ]

    # 1. 요청문 고치기
    for attempt in range(2):
        try:
            data = await call_upstage(
                messages,
                response_format={"type": "json_object"},
                temperature=0.3,
            )
            content = data["choices"][0]["message"]["content"]
            if not content or not content.strip():
                logger.warning("api_fix 요청문 수정 결과 내용이 비어 있음 (시도 %d/2)", attempt + 1)
                if attempt == 0:
                    await asyncio.sleep(1)
                continue
            parsed = json.loads(content)
            new_refined_prompt = parsed.get("refined_prompt", req.refined_prompt)
            if not new_refined_prompt:
                logger.warning("api_fix 요청문 수정 결과가 비어 있음 (시도 %d/2)", attempt + 1)
                if attempt == 0:
                    await asyncio.sleep(1)
                continue
            break
        except json.JSONDecodeError as e:
            logger.error("api_fix 요청문 수정 JSON 파싱 실패 (시도 %d/2): %s", attempt + 1, str(e))
            if attempt == 0:
                await asyncio.sleep(1)
            continue
        except Exception as e:
            logger.error("api_fix 요청문 수정 Upstage 호출 실패 (시도 %d/2): %s", attempt + 1, str(e))
            if attempt == 0:
                await asyncio.sleep(1)
            continue
    else:
        raise HTTPException(status_code=500, detail="잠시 후 다시 시도해 주세요.")

    # 2. 고친 요청문으로 run 실행
    run_result = await execute_run(new_refined_prompt)

    return FixResponse(refined_prompt=new_refined_prompt, result=run_result.result)


# ============================================================
# 받은 문자 사기 확인
# ============================================================

SYSTEM_SCAM_CHECK = """당신은 어르신이 받은 문자가 사기(스미싱, 보이스피싱)인지 쉬운 말로 알려 주는 도우미입니다. 코드가 찾은 위험 신호 목록도 함께 받습니다. 출력은 JSON만:

{"level": "위험" | "주의" | "신호 없음", "reasons": [이유를 20자 안팎의 쉬운 존댓말로 최대 3개]}

문자에 실제로 적힌 내용만 근거로 이유를 씁니다. 문자에 없는 발신 번호, 표현의 출처, 계좌번호 같은 추측은 쓰지 않습니다. 전화번호와 계좌번호를 구분한다. 문자에 적힌 숫자가 무엇인지 확실하지 않으면 언급하지 않는다.

코드 규칙이 찾은 위험 신호 목록(signals)이 비어 있으면, AI가 독자적으로 판단하지 말고 {"level": "신호 없음", "reasons": []} 으로 답합니다.

코드 규칙이 "위험"으로 판정한 경우, AI도 "위험"으로 판단해야 합니다. 코드 판정이 "위험"이면 AI 판단으로 "주의"로 낮추지 않습니다. 코드 판정이 "주의"이면 AI도 "주의"로 판단하되, 더 강한 신호가 있을 때만 "위험"으로 올립니다.

위험 신호 목록에 있는 신호에 대해서만 reasons를 씁니다. 목록에 없는 내용으로 reasons를 만들지 않습니다.

기관 이름(우체국, 은행, 택배, 건강보험, 검찰, 경찰, 지검, 검찰청, 수사관, 경찰서, 법원, 금감원, 금융감독원, 국세청, 카드사 등)이 문자에 있더라도 그 자체로는 위험 신호가 아닙니다. 기관 이름이 링크, 돈 요구, 개인정보 요구, 앱 설치 중 하나와 함께 있을 때도, 실제로 그 기관을 사칭하고 있다는 근거가 있을 때만 '기관 사칭'으로 판단합니다. 결제 예정 금액을 알려주거나 은행/카드사 앱 확인을 안내하는 것은 정상적인 안내이며 그 자체로는 위험 신호가 아닙니다.

'결제 사칭' 신호가 있을 때는 반드시 reasons에 "모르는 결제가 됐다며 놀라게 해서 전화를 걸게 만드는 수법이에요. 문자 속 번호 말고 카드 뒷면의 공식 번호로 확인하세요."를 포함하세요.
"""

def rule_check(message: str):
    """코드 규칙으로 사기 판정. (rule_level, rule_reasons, signals)를 반환."""
    signals = []
    text = message

    # --- 링크 ---
    if re.search(r'(http|www|bit\.ly|(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,})', text, re.IGNORECASE):
        signals.append("링크")

    # --- 계좌 변경 안내 ---
    if any(kw in text for kw in ["계좌가 변경", "계좌 변경", "새 계좌로", "새 계좌",
                                   "계좌가 바뀌", "변경된 계좌"]):
        signals.append("계좌 변경")

    # --- 돈 요구 ---
    money_kw = ["송금", "입금", "이체", "문화상품권", "기프트카드", "대출",
                "돈 보내", "돈 요구", "납부해", "결제해"]
    if any(kw in text for kw in money_kw):
        signals.append("돈 요구")
    elif "계좌" in text and any(kw in text for kw in ["보내", "알려", "입금"]):
        signals.append("돈 요구")

    # --- 개인정보 요구 ---
    has_pii = any(kw in text for kw in ["비밀번호", "인증번호", "주민번호"])
    has_id_send = any(kw in text for kw in ["신분증 사진", "신분증 보내", "신분증 앞뒤"])
    if has_pii or has_id_send:
        signals.append("개인정보 요구")

    # --- 앱 설치 요구 ---
    has_app = any(kw in text for kw in ["앱 설치", "설치해", "apk", "원격"])
    if has_app:
        signals.append("앱 설치 요구")

    # --- 재촉·위협 ---
    if any(kw in text for kw in ["오늘 안", "즉시", "지금 바로", "정지", "압류", "체포", "연체"]):
        signals.append("재촉·위협")

    # --- 가족 사칭 ---
    if any(kw in text for kw in ["엄마", "아빠"]) and any(kw in text for kw in ["폰 고장", "액정", "번호 바뀌", "새 번호"]):
        signals.append("가족 사칭")

    # --- 기관 사칭 + 돈/링크 요구 ---
    org_names = ["한국전력", "한전", "국민건강보험", "건강보험", "국세청", "검찰", "경찰",
                 "은행", "택배사", "우체국", "도시가스", "수도사업소", "관리사무소"]
    has_org = any(kw in text for kw in org_names)
    money_kw2 = ["가상계좌", "입금", "송금", "이체", "돈 보내", "납부해", "결제"]
    has_money_or_link = any(kw in text for kw in money_kw2) or '링크' in signals
    if has_org and has_money_or_link:
        signals.append("기관 사칭·돈 요구")

    # --- 결제 사칭 (새 규칙) ---
    # ("결제" 또는 "승인") + (본인아닐/문의/연락) + 전화번호 → 위험
    # 단, "누적"이 있고 verify 요청이 없으면 진짜 카드 알림 → 건너뜀
    has_payment = "결제" in text or "승인" in text
    requires_verify = ("본인 아닐" in text or "본인이 아닌" in text or
                       "문의" in text or "연락" in text)
    has_phone = bool(re.search(r'\d{2,4}[-]\d{3,4}', text))
    has_cumulative = "누적" in text

    if has_cumulative and not requires_verify:
        # 진짜 카드 알림 형태(누적 금액 안내), 규칙 건너뜀
        pass
    elif has_payment and requires_verify and has_phone:
        signals.append("결제 사칭")

    # --- rule_level 결정 ---
    rule_level = code_rule_judge(signals)

    # --- rule_reasons 생성 ---
    rule_reasons = []
    reason_map = {
        "링크": "문자 안에 링크가 있어요.",
        "돈 요구": "돈을 보내라고 해요.",
        "기관 사칭·돈 요구": "경찰·은행 같은 기관을 사칭하며 돈을 요구해요.",
        "결제 사칭": "모르는 결제가 됐다며 놀라게 해서 전화를 걸게 만드는 수법이에요. 문자 속 번호 말고 카드 뒷면의 공식 번호로 확인하세요.",
        "재촉·위협": "지금 바로 안 하면 큰일 난다고 재촉해요.",
        "개인정보 요구": "비밀번호나 주민번호 같은 개인정보를 요구해요.",
        "앱 설치 요구": "앱을 설치하라고 해요.",
        "가족 사칭": "가족을 사칭하며 급하니 도와 달라고 해요.",
        "계좌 변경": "계좌가 바뀌었다고 돈을 보내래요.",
    }
    for s in signals:
        if s in reason_map:
            rule_reasons.append(reason_map[s])

    return rule_level, rule_reasons, signals


def code_rule_judge(signals: list) -> str:
    """코드 규칙 판정: 위험 > 주의 > 신호 없음."""
    if "링크" in signals:
        return "위험"
    if "결제 사칭" in signals:
        return "위험"
    if "기관 사칭·돈 요구" in signals:
        return "위험"
    if "가족 사칭" in signals and "돈 요구" in signals:
        return "위험"
    if "계좌 변경" in signals:
        return "위험"
    if len(signals) >= 1:
        return "주의"
    return "신호 없음"


class ScamCheckRequest(BaseModel):
    message: str


class ScamCheckResponse(BaseModel):
    level: str
    reasons: list
    signals: list


@app.post("/api/scam-check")
async def api_scam_check(request: Request):
    """사용자가 붙여 넣은 문자의 사기 여부를 코드와 AI로 판정합니다."""
    try:
        body = await request.json()
        req = ScamCheckRequest(**body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"요청 파싱 실패: {str(e)}")

    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message는 비어 있을 수 없습니다.")

    # 입력 길이 제한 (2000자 초과 시 400)
    if len(req.message) > MAX_INPUT_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"message가 {len(req.message)}자로 허용 길이({MAX_INPUT_LENGTH}자)를 초과했습니다."
        )

    # 1. 개인정보 가리기
    masked = mask_pii(req.message)

    # 2. 코드 규칙 판정 (Solar보다 먼저)
    rule_level, rule_reasons, signals = rule_check(masked)

    # 3. Solar Pro 4 호출
    ai_level = rule_level
    ai_reasons = []
    ai_ok = True
    try:
        data = await call_upstage(
            messages=[
                {"role": "system", "content": SYSTEM_SCAM_CHECK},
                {"role": "user", "content": masked},
            ],
            response_format={"type": "json_object"},
            temperature=0.3,
        )
        content = data["choices"][0]["message"]["content"]
        if content and content.strip():
            parsed = json.loads(content)
            ai_level = parsed.get("level", rule_level) or rule_level
            ai_reasons = parsed.get("reasons", [])
            if not isinstance(ai_reasons, list):
                ai_reasons = []
        else:
            ai_ok = False
    except (json.JSONDecodeError, KeyError, Exception) as e:
        logger.error("scam-check AI 호출/파싱 실패: %s", str(e))
        ai_ok = False

    # 로깅: rule_level과 ai_level만 (메시지 원문 제외)
    logger.info("scam-check rule_level=%s ai_level=%s", rule_level, ai_level)

    # 4. 최종 level = 더 높은 쪽 (위험 > 주의 > 신호 없음)
    level_order = {"위험": 3, "주의": 2, "신호 없음": 1}
    final_level = rule_level if level_order.get(rule_level, 0) >= level_order.get(ai_level, 0) else ai_level

    # 5. reasons: 규칙 이유 앞에, AI 이유 뒤에 합침 (중복 제거, 최대 3개)
    combined = list(rule_reasons)
    seen = set(combined)
    for r in ai_reasons:
        if r and r not in seen:
            combined.append(r)
            seen.add(r)

    # 6. AI 호출 실패 시 처리
    if not ai_ok:
        if not rule_reasons:
            # 규칙에도 안 걸리면 주의로 올리고 fallback 이유 추가
            final_level = "주의"
            combined.append("AI 확인이 잠깐 안 됐어요. 의심되면 112에 확인하세요.")
        else:
            # 규칙이 걸렸으면 그 이유를 그대로 쓰고 fallback 추가
            combined.append("AI 확인이 잠깐 안 됐어요. 의심되면 112에 확인하세요.")

    # 계좌 변경 신호가 없는데 reasons에 "계좌"가 들어 있으면 제거
    code_has_account = "계좌 변경" in signals
    combined = [r for r in combined if not (not code_has_account and "계좌" in r)]

    return ScamCheckResponse(level=final_level, reasons=combined[:3], signals=signals)


# 정적 파일 서빙 — 개발 중 캐시 방지
@app.middleware("http")
async def no_cache_static_files(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    # 정적 파일(.js, .css)과 HTML 루트(/) 모두 캐시 방지
    if path.endswith(".js") or path.endswith(".css") or path == "/" or path.endswith(".html"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

# ============================================================
# 요청 횟수 제한 미들웨어 — /api/ 요청에만 적용
# ============================================================
@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
        ip = get_client_ip(request)
        if not check_rate_limit(ip):
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=429, content={"detail": "too_many"})
    return await call_next(request)

# ============================================================
# GET /health — Upstage 호출 없이 상태만 반환
# ============================================================
@app.get("/health")
async def health_check():
    return {"status": "ok", "version": VERSION}

app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
