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
        body = request.json() if hasattr(request, 'json') else None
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