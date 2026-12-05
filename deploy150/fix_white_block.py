"""修白块 + 嘴不张：
① 嘴区上移（60~94% → 56~86%，原来压到下巴）
② 纵向位移减半（h/2 → h/4，原来拉伸 229px 把下巴拉出边界露出白底）
③ 掩码椭圆收紧（0.60/0.55 → 0.52/0.42），避免采样越界
④ 去掉 1.6× 视觉增益（叠在上面的位移已经够）
"""
P = "/root/host-svc/lam_api.py"
s = open(P, encoding="utf-8").read()

# ① 嘴区
old_box = '''    return (hx + int(hw * 0.22), hy + int(hh * 0.60),
            hx + int(hw * 0.78), hy + int(hh * 0.94))'''
new_box = '''    return (hx + int(hw * 0.24), hy + int(hh * 0.56),
            hx + int(hw * 0.76), hy + int(hh * 0.86))'''
if old_box in s:
    s = s.replace(old_box, new_box, 1)
    print("① 嘴区 60~94% → 56~86%")

# ② 纵向位移
old_vert = '''    vert = np.where(rel >= 0, rel * open_amt * (h / 2), rel * up_amt * (h / 2))'''
new_vert = '''    vert = np.where(rel >= 0, rel * open_amt * (h / 4), rel * up_amt * (h / 4))'''
if old_vert in s:
    s = s.replace(old_vert, new_vert, 1)
    print("② 位移 h/2 → h/4")

# ③ 去掉 1.6 增益
old_gain = '''    map_x = xs + horiz * 1.6
    map_y = ys + vert * 1.6'''
new_gain = '''    map_x = xs + horiz
    map_y = ys + vert'''
if old_gain in s:
    s = s.replace(old_gain, new_gain, 1)
    print("③ 去掉 1.6× 增益")

# ④ 椭圆收紧
old_mask = '''    cv2.ellipse(mask, (w // 2, h // 2), (int(w * 0.60), int(h * 0.55)), 0, 0, 360, 1.0, -1)'''
new_mask = '''    cv2.ellipse(mask, (w // 2, h // 2), (int(w * 0.52), int(h * 0.42)), 0, 0, 360, 1.0, -1)'''
if old_mask in s:
    s = s.replace(old_mask, new_mask, 1)
    print("④ 椭圆 0.60/0.55 → 0.52/0.42")

open(P, "w", encoding="utf-8").write(s)

import ast
ast.parse(open(P, encoding="utf-8").read())
print("语法 OK")
