"""覆盖率巡检：摘要长度 ÷ 原文长度，捞出"覆盖可疑"章节人工复核。

背景（2026-10-14 CJS 单验收）：ch1477 每条 claim 都对得上原文，却只覆盖了末段约 40%、
漏掉章题主线事件——**"为真"不等于"概括到位"**（truthfulness != coverage）。
定长概括天然有覆盖长尾，本脚本不设硬闸，只按 ratio 排序给关注名单，
最低 N 章由人工读原文定性（漏主线 → 该章 --force 重灌）。

只读：不写库、不动文件。用法：
    .venv\\Scripts\\python.exe backend/scripts/coverage_check.py --book-name 超神机械师 --book-dir "小说/超神机械师"
"""
import argparse
import sqlite3
from pathlib import Path

DB = r"C:\Users\w3013\.ai_novel\data\novel_agent.db"


def main() -> None:
    ap = argparse.ArgumentParser(description="摘要覆盖率巡检（只读）")
    ap.add_argument("--book-name", required=True, help="库中 book_name")
    ap.add_argument("--book-dir", required=True, help="源 txt 目录（前导号文件名）")
    ap.add_argument("--db", default=DB)
    ap.add_argument("--top", type=int, default=25, help="列出最低 N 章")
    args = ap.parse_args()

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT chapter_no, summary FROM chapter_summaries WHERE book_name=? ORDER BY chapter_no",
        (args.book_name,),
    ).fetchall()
    con.close()
    if not rows:
        print(f"!! 库中无此书概括: {args.book_name}")
        return

    src_len = {}
    for f in Path(args.book_dir).glob("*.txt"):
        try:
            src_len[int(f.name[:4])] = len(f.read_text(encoding="utf-8", errors="replace").strip())
        except ValueError:
            continue

    data = []
    for ch, s in rows:
        s = (s or "").strip()
        sl = src_len.get(ch, 0)
        data.append((ch, len(s), sl, len(s) / sl if sl else 0.0))

    data.sort(key=lambda r: r[3])
    print(f"=== {args.book_name}：{len(data)} 章 ===")
    print(f"=== {args.top} lowest summary/source ratio（under-coverage suspects）===")
    print("%6s %8s %9s %8s" % ("ch", "sum_len", "src_len", "ratio"))
    for ch, sl, scl, ratio in data[: args.top]:
        print("%6d %8d %9d %8.4f" % (ch, sl, scl, ratio))

    ratios = sorted(r[3] for r in data)
    n = len(ratios)
    print("\n=== ratio distribution over %d chapters ===" % n)
    for lo, hi in [(0, .10), (.10, .15), (.15, .20), (.20, .30), (.30, 1.01)]:
        c = sum(1 for r in ratios if lo <= r < hi)
        print("  ratio [%.2f,%.2f) = %4d  (%.1f%%)" % (lo, hi, c, 100.0 * c / n))
    print("  median ratio = %.4f" % ratios[n // 2])
    p10 = ratios[n // 10]
    print("  P10 ratio = %.4f（本书自身分布口径；低于 P10 的 %d 章进人工关注名单，"
          "不用绝对阈值——各书摘要长度量级不同）" % (p10, n // 10))


if __name__ == "__main__":
    main()
