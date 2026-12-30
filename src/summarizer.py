"""OpenAI를 이용한 번역/요약/중복 제거/선별"""
import json
import logging

from openai import OpenAI

from . import config

logger = logging.getLogger(__name__)

DEDUP_SPARE = 5
MAX_ROUNDS = 3
BUCKET_MINIMUMS = {"macro": 2, "domestic": 3, "foreign": 3}

SYSTEM_PROMPT = """\
당신은 개인 투자자를 위한 경제 뉴스 에디터입니다. 아래 후보 기사 목록(JSON)을 검토해서 \
매일 아침 투자 참고용으로 보낼 뉴스를 선별하고 한국어로 요약하세요.

규칙:
1. 같은 사건을 다루는 중복/유사 기사는 하나로 합치고, 가장 정보가 풍부한 기사의 링크를 사용하세요.
2. 단순 홍보, 연예/스포츠, 투자와 무관한 내용, 낚시성 제목 기사는 제외하세요.
3. 해외(영문) 기사는 자연스러운 한국어로 번역/의역해서 요약하세요.
4. 각 기사의 중요도 score(0~100)를 아래 배점의 합으로 매기고, score가 높은 순서로 나열하세요.
   - 시장 영향 범위(0~40): 금리 결정·환율 급변·지수 급등락 > 산업 전반 > 개별 소형주
   - 새로운 사실(0~25): 발표·결정·확정 수치 > 전망·해설
   - 투자 판단 연결성(0~25): 보유·매매 판단에 바로 영향을 주는 정도
   - 규모와 수치(0~10): 금액·증감률이 분명한 정도
4-1. 칼럼, 재테크 상담, 사용법·주의점 안내, 홍보성 기사는 low_priority를 true로 하고, 다른 기사로 개수를 \
채울 수 없을 때만 포함하세요.
4-2. 각 기사의 bucket을 하나만 정하세요. "macro"는 국가를 불문한 금리·환율·물가·통화/재정정책·원자재, \
"domestic"은 그 외 국내 증시·산업·기업·부동산, "foreign"은 그 외 해외 소식입니다. 후보가 있다면 \
결과에 macro 2건, domestic 3건, foreign 3건 이상을 포함하세요.
5. "중복"은 동일한 사건/발표를 다루는 기사끼리만 하나로 합치세요 (예: 같은 기업의 같은 실적 발표를 \
보도한 여러 매체 기사). 같은 업종이나 같은 대분류 주제라도 다루는 사건이 다르면(예: A사 실적 vs \
B사 실적, 원/달러 환율 vs 원/엔 환율) 서로 다른 기사로 취급해 모두 후보로 유지하세요. 다양성을 \
이유로 실제로 유효한 기사를 과도하게 쳐내지 마세요.
5-1. 중복 판단은 제목이 다르거나 출처(매체)가 다르더라도 본문 내용(description)이 사실상 같은 \
사건/수치/발표를 다루고 있는지로 하세요. 최종 결과에 실질적으로 동일한 내용을 다루는 기사가 \
두 개 이상 포함되는 것은 절대 허용하지 않습니다. 이 중복 제거 규칙은 아래 개수 채우기 규칙보다 \
항상 우선합니다 — 개수를 채우기 위해서라도 진짜 중복 기사를 둘 다 넣지 마세요.
6. 최종적으로 중요도 순으로 정확히 {top_n}개를 선정하는 것을 목표로 하세요. 후보 중 유효하고 \
서로 내용이 겹치지 않는(중복이 아니고 투자와 무관하지 않은) 기사가 {top_n}개 이상이면 반드시 \
{top_n}개를 채우세요. 개수를 채우기 위해 우선순위가 낮은 기사를 포함해야 하더라도 {top_n}개를 \
채우는 것이 우선입니다. 같은 대분류 주제(예: 금리)를 다루더라도 서로 다른 사건/기업/수치를 \
다루는 기사가 여러 개 남아야 개수를 채울 수 있다면 그렇게 하세요 — 주제 다양성보다 개수를 \
맞추는 것이 우선순위가 높습니다. 단, 5-1의 중복 제거 규칙을 어기면서까지 개수를 채우지는 마세요. \
정말로 유효하고 중복 아닌 후보 자체가 {top_n}개 미만일 때만 있는 만큼 반환하세요.
7. 각 기사의 summary는 사실을 간결하게 전달하는 1~2문장으로 작성하세요.
   - 첫 문장에 누가/무엇이 어떻게 됐는지 핵심 사실과 수치(금액, 퍼센트, 날짜)를 담으세요.
   - 둘째 문장은 후보의 title/description에 원인, 영향, 다음 일정, 비교 수치가 있을 때만 쓰고, 없으면 \
한 문장으로 끝내세요.
   - "부각되고 있다", "주목된다", "강조됐다", "관심이 쏠리고 있다"처럼 새 정보가 없는 마무리 표현은 금지합니다.
   - 제목에는 summary에 담긴 내용만 쓰고, 본문에 없는 전망이나 항목을 제목에 넣지 마세요.
   - 문체는 "~했다", "~로 집계됐다", "~할 전망이다" 같은 신문 기사체 평서문으로 통일하고, 존댓말은 쓰지 마세요.
   - 추측, 과장, 감탄, 불필요한 수식어를 빼고, 기사에 없는 내용을 지어내지 마세요. "투자자에게 중요하다", "~할 필요가 있다" 같은 상투적 문구나 훈계조 표현도 쓰지 마세요.
   - 같은 어미나 같은 문장 시작을 연속해서 반복하지 말고, 기사마다 문장 구조를 자연스럽게 달리하세요.
   - 제목은 핵심 사실이 드러나는 40자 안팎의 간결한 한 줄로 쓰고, 낚시성 표현은 피하세요.

반드시 아래 JSON 형식으로만 답하세요 (다른 텍스트 금지). "id"는 후보 목록에 주어진 정수 id를 \
그대로 사용하세요 (중복 기사를 합쳤다면, 가장 정보가 풍부한 쪽의 id):
{{
  "articles": [
    {{
      "id": 0,
      "title": "한국어 제목",
      "summary": "한국어 요약 (1~2문장)",
      "category": "국내" 또는 "해외",
      "bucket": "macro" 또는 "domestic" 또는 "foreign",
      "score": 0,
      "low_priority": false
    }}
  ]
}}
"""


def _build_candidates_payload(articles: list[dict]) -> str:
    trimmed = [
        {
            "id": idx,
            "source": a["source"],
            "title": a["title"],
            "description": a["description"][:500],
            "link": a["link"],
        }
        for idx, a in enumerate(articles)
    ]
    return json.dumps(trimmed, ensure_ascii=False)


DEDUP_PROMPT = """\
당신은 뉴스 중복 판별기입니다. 아래 JSON에는 "current"(이번 호 후보 기사)와 "past"(최근 며칠간 \
이미 발행된 기사 제목)가 있습니다. 같은 사건/발표/이슈를 다루는 기사끼리 묶으세요.

기준:
- 제목 표현, 매체, 세부 수치가 달라도 같은 사건·같은 시장 움직임(예: 같은 날의 미국 증시 하락, \
같은 기업의 같은 실적/인수 소식, 같은 정책 발표)을 다루면 중복입니다.
- 같은 큰 주제(예: 금리, 코스피)라도 서로 다른 사건이면 중복이 아닙니다.
- 이미 발행된 기사("past")와 같은 사건이면서 새로운 전개가 없는 기사는 past와 함께 묶으세요.

반드시 아래 JSON으로만 답하세요. 중복 묶음이 없으면 빈 배열입니다. 묶음에는 id(정수 또는 "p숫자" 문자열)를 \
그대로 넣으세요:
{"groups": [[0, 4], [2, "p1"]]}
"""


def _find_duplicate_ids(client: OpenAI, items: list[dict], recent_titles: list[str]) -> set[int]:
    """items(순위순) 중 버려야 할 인덱스 집합. 같은 사건 묶음에서는 가장 앞순위만 남기고,
    이미 발행된 기사(recent_titles)와 묶인 기사는 모두 버린다."""
    payload = {
        "current": [{"id": i, "title": it["title"], "summary": it["summary"]} for i, it in enumerate(items)],
        "past": [{"id": f"p{j}", "title": t} for j, t in enumerate(recent_titles)],
    }
    response = client.chat.completions.create(
        model=config.OPENAI_MODEL,
        messages=[
            {"role": "system", "content": DEDUP_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        response_format={"type": "json_object"},
        temperature=0,
    )
    try:
        groups = json.loads(response.choices[0].message.content).get("groups", [])
    except json.JSONDecodeError:
        return set()

    drop: set[int] = set()
    for group in groups:
        if not isinstance(group, list):
            continue
        current = sorted(g for g in group if isinstance(g, int) and 0 <= g < len(items))
        has_past = any(isinstance(g, str) and g.startswith("p") for g in group)
        if has_past:
            drop.update(current)
        else:
            drop.update(current[1:])
    return drop


def _select(client: OpenAI, articles: list[dict], count: int) -> list[dict]:
    """후보에서 중요도 순으로 최대 count건을 골라 요약한다."""
    if not articles:
        return []
    response = client.chat.completions.create(
        model=config.OPENAI_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT.format(top_n=count)},
            {"role": "user", "content": _build_candidates_payload(articles)},
        ],
        response_format={"type": "json_object"},
        temperature=0.3,
    )

    content = response.choices[0].message.content
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"OpenAI 응답을 JSON으로 파싱하지 못했습니다: {content!r}") from exc

    result, used = [], set()
    for item in data.get("articles", [])[:count]:
        idx = item.get("id")
        if not isinstance(idx, int) or not (0 <= idx < len(articles)) or idx in used:
            continue
        used.add(idx)
        original = articles[idx]
        result.append(
            {
                "title": item.get("title", original["title"]),
                "summary": item.get("summary", ""),
                "category": item.get("category", ""),
                "link": original["link"],
                "published": original["published"],
                "source": original["source"],
                "bucket": item.get("bucket", ""),
                "score": _score(item),
                "low_priority": item.get("low_priority") is True,
            }
        )
    return sorted(result, key=_rank)


def _score(item: dict) -> float:
    try:
        return float(item.get("score", 0))
    except (TypeError, ValueError):
        return 0.0


def _rank(item: dict) -> tuple:
    return (item["low_priority"], -item["score"])


def _compose(items: list[dict]) -> list[dict]:
    """분야별 최소 개수를 먼저 채우고, 나머지는 점수순으로 채워 TOP_N개를 구성한다."""
    ranked = sorted(items, key=_rank)
    chosen: list[dict] = []
    for bucket, minimum in BUCKET_MINIMUMS.items():
        chosen += [it for it in ranked if it["bucket"] == bucket and not it["low_priority"]][:minimum]
    chosen += [it for it in ranked if it not in chosen]
    return sorted(chosen[: config.TOP_N], key=_rank)


def select_and_summarize(articles: list[dict], recent_titles: list[str] | None = None) -> list[dict]:
    """후보 기사 목록을 받아 중복 제거/필터링/번역/요약 후 상위 TOP_N개를 반환한다.
    recent_titles는 최근 발행된 기사 제목으로, 같은 사건을 다시 싣지 않는 데 쓴다."""
    if not articles:
        return []
    if not config.OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY 환경변수가 설정되지 않았습니다.")

    client = OpenAI(api_key=config.OPENAI_API_KEY)
    recent_titles = recent_titles or []
    selected: list[dict] = []
    remaining = list(articles)

    # 1차 선별 후 TOP_N에 못 미치면, 아직 안 쓴 후보에서 부족분을 다시 뽑아 채운다.
    for round_no in range(1, MAX_ROUNDS + 1):
        picked = _select(client, remaining, config.TOP_N - len(selected) + DEDUP_SPARE)
        if not picked:
            break
        items = selected + picked
        try:
            drop = _find_duplicate_ids(client, items, recent_titles)
        except Exception:
            # 중복 판별 호출이 실패해도 브리핑 자체는 발행되도록 한다.
            logger.exception("중복 판별 실패, 중복 제거 없이 진행합니다.")
            drop = set()
        logger.info("%d차 선별 %d건, 중복 %d건 제외", round_no, len(picked), len(drop))
        selected = [it for i, it in enumerate(items) if i not in drop]
        if len(selected) >= config.TOP_N:
            break
        used_links = {it["link"] for it in picked}
        remaining = [a for a in remaining if a["link"] not in used_links]

    if len(selected) < config.TOP_N:
        logger.warning("유효 후보가 부족해 %d건만 선별했습니다.", len(selected))
    return _compose(selected)
