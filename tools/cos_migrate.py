#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 catalog 里还指向本地文件的模型补传到 COS，并改写成完整 URL。

    source .env.local && .venv/bin/python tools/cos_migrate.py

适用场景：之前几只是在「没配 COS」的时候发布的，catalog 里写的是 models/xxx.glb。
跑一遍之后整个清单都指向 COS，服务器上就不用再放那几十 MB 模型了。
已经传过的条目会跳过，重复跑是安全的。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cos  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist" / "gallery"


def main():
    cat_path = OUT / "catalog.json"
    if not cat_path.is_file():
        raise SystemExit("还没有 dist/gallery/catalog.json，先发布一只标本")

    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    items = catalog.get("items") or []
    if not items:
        raise SystemExit("catalog 里没有条目")

    moved = skipped = missing = 0
    for item in items:
        for field in ("glb", "ply"):
            value = item.get(field) or ""
            if not value:
                continue
            if value.startswith("http"):
                skipped += 1
                continue
            path = OUT / value
            if not path.is_file():
                print(f"  ! 本地文件不存在，跳过：{value}")
                missing += 1
                continue
            url = cos.put_file(path, f"models/{path.name}", cos.content_type_for(path))
            item[field] = url
            moved += 1
            print(f"  {path.name} → {url}")

    if moved:
        tmp = cat_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(cat_path)

    print(f"\n完成：上传 {moved} 个，已在 COS {skipped} 个，缺失 {missing} 个")
    if moved:
        print("本地 dist/gallery/models/ 现在只是备份，可以删掉腾空间：")
        print("  rm -rf dist/gallery/models")
    return 0


if __name__ == "__main__":
    sys.exit(main())
