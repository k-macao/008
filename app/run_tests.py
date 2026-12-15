"""CLI 入口：python -m app.run_tests [--only sina,jin10] [--send-pushplus] [--json] [--check-only]

退出码：0 = 全部通过或跳过；1 = 有失败；2 = 参数错误。
"""

from __future__ import annotations

import argparse
import json
import sys

from app.clients.deepseek import check_deepseek
from app.clients.jin10 import check_jin10
from app.clients.pushplus import check_pushplus
from app.clients.sina import check_sina
from app.clients.ths import check_ths
from app.config import SERVICE_LABELS, Settings, mask_token
from app.results import CheckResult

ALL_SERVICES = ["sina", "pushplus", "jin10", "deepseek", "ths"]


def run_one(service: str, settings: Settings, send_pushplus: bool, timeout: float) -> CheckResult:
    token = settings.token_for(service)
    if service == "sina":
        return check_sina(token, settings.sina_mcp_url, timeout=timeout)
    if service == "pushplus":
        return check_pushplus(token, send=send_pushplus, timeout=timeout)
    if service == "jin10":
        return check_jin10(token, settings.jin10_mcp_url, timeout=timeout)
    if service == "deepseek":
        return check_deepseek(token, model=settings.deepseek_model, timeout=max(timeout, 60.0))
    if service == "ths":
        return check_ths(token, timeout=timeout)
    raise ValueError(f"未知服务: {service}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="008 测试环境连通性测试")
    parser.add_argument("--only", default="", help="只测指定服务，逗号分隔，如 sina,jin10")
    parser.add_argument("--send-pushplus", action="store_true", help="实际发送一条 PushPlus 测试消息")
    parser.add_argument("--timeout", type=float, default=30.0, help="单服务超时秒数（默认 30）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--check-only", action="store_true", help="只检查环境变量是否齐全，不联网")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings.from_env()

    services = ALL_SERVICES
    if args.only.strip():
        services = [s.strip() for s in args.only.split(",") if s.strip()]
        unknown = [s for s in services if s not in ALL_SERVICES]
        if unknown:
            print(f"未知服务: {', '.join(unknown)}（可选: {', '.join(ALL_SERVICES)}）", file=sys.stderr)
            return 2

    send_pushplus = args.send_pushplus or settings.pushplus_send

    if args.check_only:
        rows = [
            {
                "service": s,
                "label": SERVICE_LABELS[s],
                "present": bool(settings.token_for(s)),
                "masked": mask_token(settings.token_for(s)),
            }
            for s in services
        ]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print("环境变量预检（不联网）：")
            for row in rows:
                mark = "✅" if row["present"] else "❌"
                print(f"  {mark} {row['label']:<14} {row['masked']}")
        missing = [r for r in rows if not r["present"]]
        return 1 if missing else 0

    results: list[CheckResult] = []
    for service in services:
        print(f"[{SERVICE_LABELS[service]}] 测试中…", flush=True)
        result = run_one(service, settings, send_pushplus, args.timeout)
        results.append(result)

    if args.json:
        print(json.dumps([r.to_dict() for r in results], ensure_ascii=False, indent=2))
    else:
        print("\n=== 测试结果 ===")
        for r in results:
            mark = "✅" if r.ok and not r.skipped else ("⏭️ " if r.skipped else "❌")
            print(f"{mark} {r.label:<14} {r.message}")
        passed = sum(1 for r in results if r.ok)
        failed = sum(1 for r in results if not r.ok and not r.skipped)
        skipped = sum(1 for r in results if r.skipped)
        print(f"\n通过 {passed} / 失败 {failed} / 跳过 {skipped}（共 {len(results)}）")

    return 1 if any(not r.ok and not r.skipped for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
