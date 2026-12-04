"""config.py —— 全部可调参数集中在这里，改参数不用翻代码

单位约定：长度 mm，角度 度，时间 ms
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent
CALIB_DIR = ROOT / "calib"
LOG_DIR = ROOT / "logs"

# ---------------------------------------------------------------- 相机（两个）
# 二维码单独一个相机；排爆、转盘、安置区共用另一个。
# device 可以写：序号 0/2、路径 /dev/video0，或者 by-id 里的关键字（如 "qr"）
CAM_QR = dict(
    device=0,
    width=1280, height=720,
    fourcc="MJPG",       # USB2.0 必须 MJPG，YUYV 带宽不够
    warmup_frames=5,
    flip=False,          # 装反了设 True，图会转 180 度
)

CAM_TASK = dict(
    device=2,
    width=1280, height=720,
    fourcc="MJPG",
    warmup_frames=5,
    flip=False,
)

# 旧名字，先留着，别的文件可能还在读
CAMERA = CAM_TASK

# 处理分辨率（宽）。检测都在这个尺寸上做，最后按比例换算回采集分辨率
PROCESS_WIDTH = 640

# ---------------------------------------------------------------- 光学
# 两个相机装的位置不一样，参数要分开标。
# 有 calib/camera_qr.json、calib/camera_task.json 就用它覆盖默认值。
# f_px 是对应 PROCESS_WIDTH 的焦距（像素）
OPTICS_QR = dict(
    fx=250.0,
    fy=250.0,
    ref_width=640,
    cx=None,             # None = 用画面中心
    cy=None,
    height_mm=180.0,     # 二维码相机偏低，抬头看
    tilt_deg=25.0,       # 俯角小一点，能看到更远的纸
    lateral_mm=0.0,      # 装在中线上
)

OPTICS_TASK = dict(
    fx=250.0,
    fy=250.0,
    ref_width=640,
    cx=None,
    cy=None,
    height_mm=240.0,
    tilt_deg=38.0,
    lateral_mm=40.0,
)

# 旧名字，先留着
OPTICS = OPTICS_TASK

# 微信二维码引擎的模型目录。四个文件从参考仓库拷过来：
#   视觉/PI/GKS_Competition/models/wechat_qrcode/
# 没有这个目录就自动跳过这一档，用 pyzbar 或 OpenCV 解。
WECHAT_QR_DIR = ROOT / "models" / "wechat_qrcode"

# ---------------------------------------------------------------- 颜色类别
# 每种物料: 颜色名、真实直径 D_mm（用于单目测距）、离地高度 z_mm（用于算地面距离）
RESCUE_CLASSES = {
    1: dict(name="red",       D_mm=50.0, z_mm=60.0),
    2: dict(name="yellow",    D_mm=50.0, z_mm=60.0),
    3: dict(name="green",     D_mm=50.0, z_mm=60.0),
    4: dict(name="lightblue", D_mm=50.0, z_mm=60.0),
    5: dict(name="darkblue",  D_mm=50.0, z_mm=60.0),
    6: dict(name="black",     D_mm=50.0, z_mm=60.0),
}

BOMB_CLASSES = {
    1: dict(name="blue",  D_mm=40.0, z_mm=35.0),
    2: dict(name="green", D_mm=40.0, z_mm=35.0),
    3: dict(name="red",   D_mm=40.0, z_mm=35.0),
}

# 安置区里的小球：只判"在不在"，不判颜色
ZONE_BALL = dict(name="zoneball", D_mm=40.0, z_mm=35.0)

# ---------------------------------------------------------------- 检测阈值
DETECT = dict(
    min_area_px=300,        # 处理分辨率下的最小面积
    max_area_px=60000,
    min_fill=0.45,          # 面积/外接框面积，滤掉细长干扰
    merge_iou=0.25,         # 同色框合并阈值
    conf_min=60,            # 低于此值主控必须重试
)

COLOR = dict(
    radius=24.0,            # Lab 距离半径（a,b 平面），越大越宽松
    radius_black=14.0,      # 黑色要收紧，否则和阴影混
    min_saturation=40,      # 黑球/黑圈用：低饱和区域里的高对比度
    white_balance=(1.0, 1.0, 1.0),   # 现场白平衡增益 (B,G,R)
    lock_exposure=True,
    exposure=120,           # 若锁定曝光，用这个值（0-2047，视相机而定）
)

QR = dict(
    votes=3,                # 至少 3 票
    window=5,               # 5 帧窗口
    min_module_px=1.6,      # 每模块最少像素
    pattern=r"^([1-3])\s*[+]?\s*([1-6])\s*[+]?\s*([1-3])$",
)

LINE = dict(
    roi_bottom=0.45,        # 只看画面下方 45%
    dark_v_max=90,          # V 通道低于此值算黑线（0-255）
    min_run_px=4,           # 一列上连续黑点最少长度
    track_width_mm=300.0,
    expected_half_width_px=40,   # 只找到一条线时，按半车道宽补偿
    mm_per_px_default=1.1,       # 只用一条线时的兜底像素当量（现场可调）
)

# ---------------------------------------------------------------- 安置区
ZONE = dict(
    min_radius_px=12, max_radius_px=52,   # 640 宽下的环半径范围
    min_dist_px=60,                       # 两个环心最小间距
    hough_p1=90, hough_p2=30,             # Hough 灵敏度，漏检就调低 p2
    row_tol_px=20,                        # 三个环 y 偏差的下限，实际会按半径放大
    empty_tol=28,                         # 圈内亮度跟圈外板子差多少以内算空圈
    empty_chroma=22,                      # 圈内彩度低于此值算空圈
    black_L=80,
    black_drop=25,                           # 亮度低于此值且彩度低→黑球
    black_chroma=25,
    red_ab=(201, 180),                    # 红球的 a/b 参考点
    blue_ab=(114, 85),                    # 蓝球的 a/b 参考点，判色时比谁更近
)

LINK = dict(
    port="/dev/serial0",
    baud=115200,
    timeout=0.02,
    hb_interval=0.5,        # 心跳间隔 s
    track_interval=0.05,    # 循迹上报 20Hz
)

LOG = dict(
    save_snapshots=True,    # 每次 DETECT 存一张 jpg，方便复盘
    max_snapshot_keep=200,
)


