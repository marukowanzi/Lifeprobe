#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一次真实运行的流水线日志录成回放档，供没有云端凭证时演示同一条链路。

    .venv/bin/python tools/record_replay.py --log work/e2e_run.log --work work/e2e \
        --name beetle --info '{"joints": 49}'

产物：
    assets/models/<name>_rigged.glb      （成品 GLB 副本）
    assets/models/<name>_pointcloud.ply  （成品点云副本）
    assets/jobs/replay.json              （事件流 + 交付信息）
"""
import argparse
import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACE = {"stage": 420, "log": 520, "progress": 160, "artifact": 200}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--log", required=True)
    cli.add_argument("--work", required=True)
    cli.add_argument("--name", default="beetle")
    cli.add_argument("--info", default="{}", help="覆盖 done 事件里的 info 字段（JSON）")
    args = cli.parse_args()

    events, done = [], None
    clock = 0
    for line in Path(args.log).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        clock += PACE.get(data.get("ev"), 200)
        events.append({"t": clock, "data": data})
        if data.get("ev") == "done":
            done = data
    if done is None:
        raise SystemExit("日志里没有 done 事件，先跑完一次完整流水线")

    work = Path(args.work)
    models = ROOT / "assets" / "models"
    models.mkdir(parents=True, exist_ok=True)
    glb = models / f"{args.name}_rigged.glb"
    ply = models / f"{args.name}_pointcloud.ply"
    shutil.copyfile(ROOT / done["glb"], glb)
    shutil.copyfile(ROOT / done["ply"], ply)

    override = json.loads(args.info)
    info = {**done.get("info", {}), **override}
    if not info.get("captured_at"):
        info["captured_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    done = {"ev": "done", "glb": f"assets/models/{glb.name}", "ply": f"assets/models/{ply.name}",
            "info": info, "replay": True}
    for item in events:
        if item["data"].get("ev") == "done":
            item["data"] = done

    target = ROOT / "assets" / "jobs" / "replay.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"events": events, "done": done}, ensure_ascii=False, indent=1),
                      encoding="utf-8")
    print(f"回放档已写入 {target.relative_to(ROOT)} · {len(events)} 条事件 · "
          f"GLB {glb.stat().st_size // 1024 // 1024} MB · PLY {ply.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
