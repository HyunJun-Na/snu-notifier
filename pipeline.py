# -*- coding: utf-8 -*-
"""1단계 규칙 필터 + 2단계 Claude 관련도 판정"""
import json
import os
import re

import requests

ANTHROPIC_API = "https://api.anthropic.com/v1/messages"


# ---------- 1단계: 규칙 ----------
def _norm(s):
    """대소문자·공백 무시 비교용 ("전공 진입" == "전공진입")."""
    return "".join(str(s).lower().split())


def rule_classify(title, keywords, source_id=None):
    t = _norm(title)
    for kw in keywords.get("hard_exclude") or []:
        if _norm(kw) in t:
            return "EXCLUDE"
    include = list(keywords.get("hard_include") or [])
    for group in keywords.get("scoped_include") or []:
        if source_id in (group.get("sources") or []):
            include += list(group.get("keywords") or [])
    for kw in include:
        if _norm(kw) in t:
            return "INCLUDE"
    return "AMBIGUOUS"


# ---------- 프로필 (profile.md) ----------
PROFILE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_profile_text(cfg):
    """profile.md 원문 (HTML 주석 = 사용 안내는 제외)."""
    path = os.path.join(PROFILE_DIR, cfg["profile"].get("file", "profile.md"))
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()


def build_profile(cfg):
    """판정에 쓸 프로필 문자열. profile.md가 유일한 기준."""
    return load_profile_text(cfg)


# ---------- 2단계: Claude 판정 ----------
PROMPT = """다음은 서울대 게시판에 올라온 공지 제목이다. 아래 학생 프로필에 얼마나 관련 있는지 판정하라.

[학생 프로필]
{profile}

[공지] ({source})
{title}

JSON만 출력하라 (설명·마크다운 금지):
{{"score": 0-10 정수, "category": "전공/진학|연구|교환/유학|인턴/채용|장학|행사|기타", "reason": "한 문장", "deadline": "제목에서 추정되는 마감일 YYYY-MM-DD 또는 null"}}
점수 기준: 8-10 놓치면 안 됨 / 5-7 알아두면 좋음 / 0-4 무관"""


def claude_score(post, profile, cfg):
    """애매한 글 1건을 Claude로 판정. 실패 시 안전하게 score 6(다이제스트행)."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    fallback = {"score": 6, "category": "기타",
                "reason": "판정 실패 - 안전을 위해 다이제스트 포함", "deadline": None}
    if not api_key:
        return fallback
    try:
        resp = requests.post(
            ANTHROPIC_API,
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": cfg["claude"]["model"], "max_tokens": 200,
                  "messages": [{"role": "user", "content": PROMPT.format(
                      profile=profile, source=post["source"], title=post["title"])}]},
            timeout=30,
        )
        resp.raise_for_status()
        text = resp.json()["content"][0]["text"]
        m = re.search(r"\{.*\}", text, re.S)
        result = json.loads(m.group()) if m else fallback
        result["score"] = int(result.get("score", 6))
        return result
    except Exception:
        return fallback


def process_posts(posts, cfg, profile):
    """전체 파이프라인: 규칙 → (애매하면) Claude → 라우팅 태그 부착."""
    instant, digest, dropped = [], [], []
    max_llm = int(cfg["claude"]["max_posts_per_run"])
    llm_used = 0

    for post in posts:
        rule = rule_classify(post["title"], cfg["keywords"], post.get("source_id"))
        if rule == "EXCLUDE":
            post["verdict"] = {"score": 0, "reason": "규칙 제외"}
            dropped.append(post)
            continue

        if llm_used < max_llm:
            post["verdict"] = claude_score(post, profile, cfg)
            llm_used += 1
        else:
            post["verdict"] = {"score": 6, "category": "기타",
                               "reason": "판정 상한 초과", "deadline": None}

        score = post["verdict"]["score"]
        if rule == "INCLUDE" and score < cfg["routing"]["digest_min_score"]:
            score = cfg["routing"]["digest_min_score"]  # hard include는 최소 다이제스트 보장
            post["verdict"]["score"] = score

        if score >= cfg["routing"]["instant_min_score"]:
            instant.append(post)
        elif score >= cfg["routing"]["digest_min_score"]:
            digest.append(post)
        else:
            dropped.append(post)
    return instant, digest, dropped
