#!/usr/bin/env python3
"""tools/make_report.py —— 生成"视觉标定报告"

用途：把当前参数、标定结果、自测成绩打成一份可直接交给队长的报告
（HTML 可直接用浏览器打开 → 打印成 PDF；同时输出同内容的 Markdown）。

    python3 -m pi_vision.tools.make_report
    python3 -m pi_vision.tools.make_report --out 报告_1113
"""

import argparse
import json
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pi_vision import config  # noqa: E402

CSS = """
body{font-family:"Microsoft YaHei",system-ui,sans-serif;max-width:900px;margin:32px auto;
     color:#1c2430;line-height:1.65;padding:0 20px}
h1{border-bottom:3px solid #1f3864;padding-bottom:8px;color:#1f3864}
h2{color:#1f3864;margin-top:28px;border-left:5px solid #1f3864;padding-left:10px}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}
th,td{border:1px solid #c9d2de;padding:7px 10px;text-align:left}
th{background:#e8eef7;font-weight:600}
code{background:#f2f5f9;padding:1px 5px;border-radius:3px;font-size:13px}
.ok{color:#1a7f37;font-weight:600}.warn{color:#b26a00;font-weight:600}
.bad{color:#c62828;font-weight:600}
.foot{margin-top:36px;color:#7a8797;font-size:12px}
"""


def sh(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return ""


def collect():
    info = {"time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "host": platform.node(), "python": platform.python_version()}
    try:
        import cv2
        info["opencv"] = cv2.__version__
    except Exception:
        info["opencv"] = "未安装"
    info["throttled"] = sh("vcgencmd get_throttled") or "非树莓派"
    info["temp"] = sh("vcgencmd measure_temp") or "-"

    cam = config.CALIB_DIR / "camera.json"
    info["camera"] = json.loads(cam.read_text(encoding="utf-8")) if cam.exists() else None

    col = config.CALIB_DIR / "colors.json"
    info["colors"] = json.loads(col.read_text(encoding="utf-8")) if col.exists() else {}

    info["optics"] = config.OPTICS
    info["params"] = {k: getattr(config, k) for k in
                      ("CAMERA", "PROCESS_WIDTH", "DETECT", "COLOR", "QR", "LINE")}
    return info


def render_html(info):
    rows = []
    for name, v in info["colors"].items():
        if name.startswith("_"):
            continue
        rows.append("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            name, v.get("L", "-"), v.get("a", "-"), v.get("b", "-"), v.get("radius", "-")))
    color_table = ("<table><tr><th>颜色</th><th>L</th><th>a</th><th>b</th><th>半径</th></tr>"
                   + "".join(rows) + "</table>") if rows else "<p class='warn'>尚未标定颜色</p>"

    cam = info["camera"]
    cam_txt = ("<p>fx={fx}, fy={fy}, cx={cx}, cy={cy}（基准宽度 {ref_width}px）</p>"
               .format(**cam)) if cam else "<p class='warn'>尚未标定内参（可选，先用默认值）</p>"

    throttle = info["throttled"]
    throttle_cls = "ok" if throttle.endswith("0x0") else "warn"

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>视觉标定报告</title><style>{CSS}</style></head><body>
<h1>视觉标定报告</h1>
<p>生成时间：{info['time']}　主机：{info['host']}　Python {info['python']}　OpenCV {info['opencv']}</p>

<h2>1. 系统状态</h2>
<table>
<tr><th>项</th><th>值</th><th>说明</th></tr>
<tr><td>欠压标志</td><td class="{throttle_cls}">{throttle}</td><td>必须是 0x0</td></tr>
<tr><td>CPU 温度</td><td>{info['temp']}</td><td>建议 &lt; 75°C</td></tr>
</table>

<h2>2. 相机内参</h2>
{cam_txt}

<h2>3. 光学安装参数</h2>
<table>
<tr><th>参数</th><th>值</th></tr>
<tr><td>离地高度 h</td><td>{info['optics']['height_mm']} mm</td></tr>
<tr><td>俯角 α</td><td>{info['optics']['tilt_deg']}°</td></tr>
<tr><td>横向偏置</td><td>{info['optics']['lateral_mm']} mm</td></tr>
<tr><td>像素当量（640 宽）</td><td>{info['optics']['fx']} px 焦距</td></tr>
</table>

<h2>4. 颜色标定</h2>
{color_table}
<p>判定规则：Lab 的 (a,b) 平面最近质心；距离超过半径→拒识。L 仅做 ±L_tol 粗筛。</p>

<h2>5. 关键阈值</h2>
<table>
<tr><th>参数</th><th>值</th></tr>
<tr><td>最小面积 / 最大面积</td><td>{info['params']['DETECT']['min_area_px']} / {info['params']['DETECT']['max_area_px']} px²</td></tr>
<tr><td>最小填充率</td><td>{info['params']['DETECT']['min_fill']}</td></tr>
<tr><td>置信度下限</td><td>{info['params']['DETECT']['conf_min']}</td></tr>
<tr><td>底色半径</td><td>{info['params']['COLOR']['radius']}</td></tr>
<tr><td>二维码票数</td><td>{info['params']['QR']['votes']} / {info['params']['QR']['window']} 帧</td></tr>
<tr><td>循迹 ROI / 阈值</td><td>{info['params']['LINE']['roi_bottom']} / V&lt;{info['params']['LINE']['dark_v_max']}</td></tr>
</table>

<h2>6. 自测</h2>
<p>在本机运行 <code>python3 -m pi_vision.main --selftest</code>，把结果填在这里。</p>
<table><tr><th>项目</th><th>结果</th></tr>
<tr><td>循迹（3 个偏移）</td><td>—</td></tr>
<tr><td>颜色 + 测距</td><td>—</td></tr>
<tr><td>协议帧</td><td>—</td></tr>
<tr><td>二维码</td><td>—</td></tr>
<tr><td>地面距离</td><td>—</td></tr>
<tr><td>转盘三点自标定</td><td>—</td></tr>
</table>

<h2>7. 现场验收记录</h2>
<table>
<tr><th>检查项</th><th>标准</th><th>实测</th><th>结论</th></tr>
<tr><td>相机锁死</td><td>俯角刻度拍照留证</td><td></td><td></td></tr>
<tr><td>冷启动到 READY</td><td>≤15s</td><td></td><td></td></tr>
<tr><td>停稳到 DETECT</td><td>≤500ms</td><td></td><td></td></tr>
<tr><td>dx/dy 与卷尺误差</td><td>≤10mm</td><td></td><td></td></tr>
<tr><td>颜色误判</td><td>0 / 20 次</td><td></td><td></td></tr>
<tr><td>二维码成功率</td><td>≥95%</td><td></td><td></td></tr>
</table>

<p class="foot">本报告由 pi_vision/tools/make_report.py 自动生成，参数取自 config.py 与 calib/*.json。</p>
</body></html>"""


def render_md(info):
    lines = [f"# 视觉标定报告", "",
             f"- 生成时间：{info['time']}",
             f"- 主机：{info['host']}　OpenCV {info['opencv']}",
             f"- 欠压标志：`{info['throttled']}`　温度：{info['temp']}", "",
             "## 光学参数", "",
             f"| 项 | 值 |", "|---|---|",
             f"| 离地高度 | {info['optics']['height_mm']} mm |",
             f"| 俯角 | {info['optics']['tilt_deg']}° |",
             f"| 横向偏置 | {info['optics']['lateral_mm']} mm |",
             f"| 焦距 | {info['optics']['fx']} px @640 |", "",
             "## 颜色标定", "",
             "| 颜色 | L | a | b | 半径 |", "|---|---|---|---|---|"]
    for name, v in info["colors"].items():
        if name.startswith("_"):
            continue
        lines.append(f"| {name} | {v.get('L','-')} | {v.get('a','-')} | "
                     f"{v.get('b','-')} | {v.get('radius','-')} |")
    lines += ["", "## 待填", "",
              "- 内参：", "- 自测：", "- 现场验收：", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(config.CALIB_DIR / "report"))
    a = ap.parse_args()
    info = collect()
    html_p = Path(a.out).with_suffix(".html")
    md_p = Path(a.out).with_suffix(".md")
    html_p.write_text(render_html(info), encoding="utf-8")
    md_p.write_text(render_md(info), encoding="utf-8")
    print(f"已生成：\n  {html_p}\n  {md_p}")
    print("用浏览器打开 html → Ctrl+P → 另存为 PDF")


if __name__ == "__main__":
    main()
