"""只读 references 下的 Markdown 章节，保留所有下级标题。"""
import argparse
import re
import sys
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "references"
DOCS = {p.stem: p for p in sorted(ROOT.glob("*.md"))
        if p.is_file() and p.resolve().parent == ROOT and not p.is_symlink()}
ALIASES = {
    "archive": "归档", "color": "调色", "covers": "封面 cover",
    "edit": "剪辑 制作", "effects": "特效 fx", "ensemble": "多人 多机位",
    "full-song": "整曲 song", "language": "口令 用语", "music-cues": "鼓点 卡点 music cues",
    "review": "改片 复核 pr", "solo-cuts": "换技 技单 solo cuts",
    "solo-review": "拆片 实例 cases", "style": "风格 参考", "tools": "工具",
    "workflow": "流程 工作流",
}
NAMES = {alias: key for key in DOCS for alias in [key, *ALIASES.get(key, "").split()]}


@lru_cache(None)
def read(key):
    lines = DOCS[key].read_text(encoding="utf-8-sig").splitlines(keepends=True)
    sections, fence = [], ""
    for n, line in enumerate(lines):
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
        elif opening := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = opening[1]
        elif heading := re.match(r" {0,3}(#{1,6})[ \t]+(.+)", line):
            sections.append((n, len(heading[1]), re.sub(r"\s+#+$", "", heading[2]).strip()))
    return lines, sections


def document(name):
    key = NAMES.get(name.strip().casefold().removesuffix(".md"))
    if key is None:
        raise ValueError(f"未知文档 {name!r}，用 --list 查别名")
    return key


def lookup(query):
    name, sep, word = query.replace("：", ":").replace("#", ":").partition(":")
    if not sep:
        word = query
    keys = [document(name)] if sep else DOCS
    word = word.strip().casefold()
    if not word:
        raise ValueError("请指定标题关键词，用 --list 查目录")
    matches = [(key, i, title) for key in keys
               for i, (_, _, title) in enumerate(read(key)[1]) if word in title.casefold()]
    matches = [m for m in matches if m[2].casefold() == word] or matches
    if not matches:
        raise ValueError(f"{query} 未匹配标题，用 --list 查目录")
    if len(matches) > 1:
        raise ValueError(f"{query} 有多个匹配，请细化查询\n" +
                         "\n".join(f"{key}:{title}" for key, _, title in matches))
    key, i, _ = matches[0]
    lines, sections = read(key)
    start, level, _ = sections[i]
    end = next((n for n, depth, _ in sections[i+1:] if depth <= level), len(lines))
    return f"references/{key}.md L{start+1}–{end}\n" + "".join(lines[start:end])


def main():
    parser = argparse.ArgumentParser(description="用 文档:标题关键词 或全库唯一标题关键词读取完整一节，支持多项。例  鼓点:听哪一下 工具:区别字")
    parser.add_argument("--list", action="store_true", help="列全部目录，或跟一个或多个文档别名")
    parser.add_argument("queries", nargs="*")
    args = parser.parse_args()
    if not args.list and not args.queries:
        parser.error("请填查询或用 --list 查目录")
    failed = False
    for query in args.queries or DOCS:
        try:
            if args.list:
                key = document(query)
                print(key, ALIASES.get(key, ""))
                for _, level, title in read(key)[1]:
                    print("  " * level + title)
            else:
                print(lookup(query))
        except ValueError as exc:
            print(exc, file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
