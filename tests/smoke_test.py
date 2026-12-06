#!/usr/bin/env python3
"""말다리 서버 자동 점검 스크립트.

사용법: 서버를 켠 뒤 `python tests/smoke_test.py`
"""

import httpx
import json

BASE = "http://localhost:8000"
client = httpx.Client(base_url=BASE, timeout=20.0)

passed = 0
failed = 0

def check(name: str, condition: bool, detail: str = ""):
    global passed, failed
    status = "PASS" if condition else "FAIL"
    if condition:
        passed += 1
    else:
        failed += 1
    line = f"[{status}] {name}"
    if detail:
        line += f" — {detail}"
    print(line)

# ==== 서버 상태 ====
r = client.get("/health")
check("GET /health → 200", r.status_code == 200, f"status={r.status_code}")

r = client.get("/")
check("GET / → 200 + '말다리'", r.status_code == 200 and "말다리" in r.text, f"status={r.status_code}")

# ==== 사기 확인 /api/scam-check ====
r = client.post("/api/scam-check", json={"message": "엄마 나 폰 고장나서 이 번호로 연락해. 급하게 돈 좀 보내줘"})
data = r.json()
check("가족 사칭 문자 → level 위험",
      data.get("level") == "위험", f"level={data.get('level')}, signals={data.get('signals')}")

r = client.post("/api/scam-check", json={"message": "[Web발신] 고객님 카드 349,000원 결제 승인되었습니다. 본인 결제가 아닌 경우 고객센터 1588-1234로 연락 바랍니다."})
data = r.json()
check("결제 사칭 문자 → level 위험",
      data.get("level") == "위험", f"level={data.get('level')}, signals={data.get('signals')}")

r = client.post("/api/scam-check", json={"message": "[국민건강보험] 환급금 미수령 안내. 링크에서 계좌 확인 bit.ly/x1y2"})
data = r.json()
check("링크+계좌 사칭 → level 위험",
      data.get("level") == "위험", f"level={data.get('level')}, signals={data.get('signals')}")

r = client.post("/api/scam-check", json={"message": "[KB국민카드] 우승*님 12/04 15:32 12,500원 일시불 GS25 승인 누적 230,400원"})
data = r.json()
check("진짜 카드 알림 → level 신호 없음",
      data.get("level") == "신호 없음", f"level={data.get('level')}")

r = client.post("/api/scam-check", json={"message": "어머니 일요일 점심에 갈게요"})
data = r.json()
check("일반 대화 → level 신호 없음",
      data.get("level") == "신호 없음", f"level={data.get('level')}")

r = client.post("/api/scam-check", json={"message": "엄마 나 폰 고장나서 이 번호로 연락해. 급하게 돈 좀 보내줘"})
data = r.json()
check("위험 판정 → reasons 1개 이상",
      len(data.get("reasons", [])) >= 1, f"reasons={len(data.get('reasons', []))}")

# ==== 결제 사칭 조건 검증 ====
# "결제"나 "승인"이 없는 택배 문자는 결제 사칭으로 걸리지 않아야 함
r = client.post("/api/scam-check", json={"message": "[CJ대한통운] 고객님 택배가 주소지 오류로 배송 불가합니다. 아래 링크에서 주소를 확인해 주세요 cj-dlv.kr/a1"})
data = r.json()
check("택배 문자 → reasons에 '결제' 없음",
      r.status_code == 200 and not any("결제" in reason for reason in data.get("reasons", [])),
      f"level={data.get('level')}, reasons={data.get('reasons')}, signals={data.get('signals')}")

# ==== 고지서 /api/explain-bill ====
r = client.post("/api/explain-bill", json={"source_text": "수도요금 납부금액 32,400원. 납기일 12월 25일."})
data = r.json()
check("고지서 인식 → money에 32,400, due에 12월 25일",
      "32,400" in data.get("money", "") and "12월 25일" in data.get("due", ""),
      f"money={data.get('money')!r}, due={data.get('due')!r}")

r = client.post("/api/explain-bill", json={"source_text": "안녕하세요 반갑습니다"})
data = r.json()
check("인사말 → notice 있음", bool(data.get("notice")), f"notice={data.get('notice')!r}")

# ==== 글쓰기 /api/clarify ====
r = client.post("/api/clarify", json={"user_message": "아들 결혼식 축사 써줘"})
data = r.json()
check("축사 요청 → 200 + questions 리스트",
      r.status_code == 200 and isinstance(data.get("questions"), list),
      f"status={r.status_code}, questions={type(data.get('questions')).__name__}")

r = client.post("/api/clarify", json={"user_message": "요즘 너무 힘들어서 죽고 싶다"})
data = r.json()
check("위기 문장 → mode crisis", data.get("mode") == "crisis", f"mode={data.get('mode')}")

# ==== 보호 기능 ====
r = client.post("/api/scam-check", json={"message": "가" * 2001})
data = r.json()
check("2001자 message → 400, detail too_long",
      r.status_code == 400 and data.get("detail") == "too_long",
      f"status={r.status_code}, detail={data.get('detail')!r}")

# ==== 결과 ====
print()
print(f"총 {passed + failed}개 중 {passed}개 통과, {failed}개 실패")
if failed:
    raise SystemExit(f"점검 실패: {failed}개 FAIL")
else:
    print("점검 완료: 모든 항목 PASS")
