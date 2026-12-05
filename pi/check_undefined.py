#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""粗扫：找出"用了但没定义"的全局名（专治 BLUE_FAMILY 这种）

不追求严谨作用域分析，只做一件事：
把文件里"被读取的名字"减去"在本文件里定义/导入过的名字"，
剩下的再减掉 Python 内建，剩下的就是可疑的未定义名。

用法：python3 check_undefined.py /home/pi/projects/car/pi_vision
"""
import ast
import builtins
import os
import sys


def scan_file(path):
    try:
        src = open(path, encoding="utf-8-sig").read()
        tree = ast.parse(src)
    except Exception as e:
        return [("解析失败: %s" % e, 0)]

    defined = set(dir(builtins))
    used = {}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            defined.add(node.name)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                for arg in (list(a.args) + list(a.kwonlyargs) +
                            list(getattr(a, "posonlyargs", []))):
                    defined.add(arg.arg)
                if a.vararg:
                    defined.add(a.vararg.arg)
                if a.kwarg:
                    defined.add(a.kwarg.arg)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                defined.add(node.id)
            else:
                used.setdefault(node.id, node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                defined.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.Global):
            for n in node.names:
                defined.add(n)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)

    bad = []
    for name, lineno in used.items():
        if name in defined:
            continue
        bad.append((name, lineno))
    return sorted(bad, key=lambda t: t[1])


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    total = 0
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__",)]
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            p = os.path.join(dirpath, f)
            bad = scan_file(p)
            if bad:
                rel = os.path.relpath(p, root)
                print("\n%s" % rel)
                for name, line in bad:
                    print("   L%-5d %s" % (line, name))
                total += len(bad)
    print("\n可疑未定义名共 %d 处" % total)


if __name__ == "__main__":
    main()
