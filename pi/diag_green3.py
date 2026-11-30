import sys

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import vision

for name in ("/tmp/good.jpg", "/tmp/bad.jpg"):
    img = cv2.imread(name)
    if img is None:
        print(name, "read fail")
        continue
    for pal in (None, ["green"]):
        items = vision.detect_scene(img, want="ball", palette=pal)["items"]
        print("%-14s palette=%-10s -> %s" % (
            name, str(pal),
            [(i["color"], i["kind"], i["cx"], i["cy"]) for i in items]))
    fr = vision.detect_scene(img, want="frustum")["items"]
    print("%-14s want=frustum   -> %s" % (
        name, [(i["color"], i["kind"], i["cx"]) for i in fr]))
