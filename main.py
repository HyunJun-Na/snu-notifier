# -*- coding: utf-8 -*-
"""메인 실행: GitHub Actions가 매일 아침(KST 08시경) 1회 실행.

순서:
1. 텔레그램 명령 처리 (키워드 수정 등) → config.yaml 반영
2. 게시판 크롤 → 지난 하루 새 글 감지
3. 규칙 필터 + Claude 판정 (프로필 페이지 실시간 참조)
4. 아침 리포트 한 통으로 발송:
   🚨 중요(8점↑) → ☀️ 일반(5~7점) → 🗑 걸러진 글 목록
"""
import hashlib
from datetime import datetime, timedelta, timezone

import crawler
import pipeline
import store
import telegram_bot as tg

KST = timezone(timedelta(hours=9))


def fmt_post(p):
    v = p["verdict"]
    dl = f"\n⏰ 마감: {v['deadline']}" if v.get("deadline") else ""
    return (f"[{p['source']}]\n{p['title']}\n"
            f"⭐ {v['score']}/10 · {v.get('category', '')} — {v.get('reason', '')}{dl}\n{p['url']}")


# 기준선 기능 도입 전부터 글이 정상 수집되던 소스. baselined_sources.json이 없을 때만 사용.
# (생활관/LnL은 파서 수정 전이라 0건이었고, 이후 추가된 소스도 여기 없으므로 첫 회는 기준선만 저장)
LEGACY_BASELINED = ("me_career", "me_scholarship", "me_undergrad",
                    "snu_events", "snu_notice", "student_notice")


def _legacy_baselined(sources, seen):
    ids = {s["id"] for s in sources}
    return [i for i in LEGACY_BASELINED if i in ids]


def main():
    cfg = store.load_config()

    # 1. 텔레그램 명령 처리 (키워드/설정 변경 시 config.yaml 저장)
    try:
        if tg.process_updates(cfg):
            store.save_config(cfg)
            cfg = store.load_config()
    except Exception as e:
        print(f"텔레그램 명령 처리 실패: {e}")

    # 2. 크롤
    seen = set(store.load_state("seen.json", []))
    first_run = len(seen) == 0
    # 기준선이 잡힌 소스 목록. 파일이 없으면(이 기능 도입 전) 기존 소스 중
    # 이미 글이 수집되던 것만 기준선 완료로 간주한다.
    baselined = store.load_state("baselined_sources.json", None)
    if baselined is None:
        baselined = [] if first_run else list(_legacy_baselined(cfg["sources"], seen))
    baselined = set(baselined)
    new_posts, errors = crawler.crawl_all(cfg["sources"], seen,
                                          None if first_run else baselined)
    if first_run:
        baselined = {s["id"] for s in cfg["sources"]}
    store.save_state("seen.json", sorted(seen))
    store.save_state("baselined_sources.json", sorted(baselined))

    now = datetime.now(KST)
    if first_run:
        tg.send(f"🔧 초기 설정 완료! 기존 글 {len(new_posts)}건을 기준선으로 저장했어요.\n"
                f"내일 아침부터 새로 올라온 글만 정리해서 보내드립니다.\n명령어 안내는 /help")
        store.save_state("last_run.json", {
            "time": now.strftime("%m/%d %H:%M"),
            "new": 0, "instant": 0, "digest": 0, "dropped": 0, "errors": errors})
        return

    # 3. 필터 + 판정
    profile = pipeline.build_profile(cfg)
    instant, digest, dropped = pipeline.process_posts(new_posts, cfg, profile)

    # 4. 아침 리포트 한 통 (섹션별 정리)
    sections = []
    if instant:
        sections.append("🚨 놓치면 안 되는 공지 (" + str(len(instant)) + "건)\n\n"
                        + "\n\n".join(fmt_post(p) for p in sorted(
                            instant, key=lambda p: -p["verdict"]["score"])))
    if digest:
        sections.append("☀️ 알아두면 좋은 공지 (" + str(len(digest)) + "건)\n\n"
                        + "\n\n".join(fmt_post(p) for p in sorted(
                            digest, key=lambda p: -p["verdict"]["score"])[:15]))
    # 걸러진 글은 리포트에서 제외하고 실행 로그에만 남김 (Actions 탭에서 확인 가능)
    for p in dropped:
        print(f"[걸러짐] {p['title'][:60]} — {p['verdict'].get('reason', '')}")

    header = f"📋 {now.strftime('%m/%d')} SNU 공지 리포트"
    # profile.md가 지난 실행 이후 바뀌었으면 리포트 머리에 한 줄 알림
    prof_hash = hashlib.sha256(profile.encode("utf-8")).hexdigest()[:12]
    prev_hash = store.load_state("profile_hash.json", {"hash": ""})["hash"]
    if prev_hash and prev_hash != prof_hash:
        header += "\n✏️ 판정 프로필(profile.md)이 변경되어 오늘부터 새 기준으로 판정했어요."
    today = now.strftime("%Y-%m-%d")
    last_report = store.load_state("report_sent.json", {"date": ""})
    if sections:
        # 새 글이 있으면 항상 발송 (같은 날 두 번째 실행이어도 그 사이 새 글만 실림)
        tg.send(header + "\n\n" + "\n\n" + ("\n" + "─" * 20 + "\n\n").join(sections))
        store.save_state("report_sent.json", {"date": today})
    elif last_report["date"] != today:
        # 새 글이 없어도 하루 한 번은 생존 신호를 보냄
        tg.send(header + "\n\n어제는 새로 올라온 글이 없었어요."
                + (f"\n⚠️ 수집 오류: {errors}" if errors else ""))
        store.save_state("report_sent.json", {"date": today})
    # 오늘 이미 리포트를 보냈고 새 글도 없으면 조용히 종료 (예약 이중화 대비)

    store.save_state("profile_hash.json", {"hash": prof_hash})
    store.save_state("last_run.json", {
        "time": now.strftime("%m/%d %H:%M"), "new": len(new_posts),
        "instant": len(instant), "digest": len(digest),
        "dropped": len(dropped), "errors": errors})
    print(f"완료: 새 글 {len(new_posts)} / 중요 {len(instant)} / 일반 {len(digest)} / 버림 {len(dropped)}")


if __name__ == "__main__":
    main()
