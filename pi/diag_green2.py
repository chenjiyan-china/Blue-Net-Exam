import sys

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import vision


def show(tag, items):
    print("%s: %d" % (tag, len(items)))
    for it in items:
        print("   ", {k: it.get(k) for k in ("color", "kind", "shape",
                                             "cx", "cy", "area", "taper",
                                             "conf")})


for name in ("/tmp/good.jpg", "/tmp/bad.jpg"):
    img = cv2.imread(name)
    if img is None:
        print(name, "读不到")
        continue
    print("=" * 60)
    print(name, img.shape)
    v2 = vision._from_v2(img, 300, 55, 50)
    show("v2", v2)
    v3 = vision._from_v3(img, None)
    show("v3", v3)
    merged = vision._merge(v2, v3)
    show("merged", merged)
    after_ignore = vision._drop_ignore(merged, img.shape[0])
    show("after_ignore", after_ignore)
    balls = [i for i in after_ignore if i["kind"] == "ball"]
    show("kind==ball", balls)
