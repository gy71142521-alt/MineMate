"""阻止明确的坐标导航请求在三元坐标不完整时产生移动副作用。"""

import re

NUMBER = r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)"
SEPARATOR = r"(?:\s*[,，、]\s*|\s+)"


def incomplete_coordinate_navigation(message: str) -> bool:
    text = message.strip()
    if not text:
        return False

    # 显式轴标签优先核验；任意顺序都可以，但X/Y/Z都必须明确出现并带值。
    axis_mentions = re.findall(r"(?<![A-Za-z])([XYZ])\s*(?:[:=]\s*)?(" + NUMBER + r")?", text, re.I)
    if axis_mentions:
        axes = {axis.lower() for axis, value in axis_mentions if value}
        return axes != {"x", "y", "z"}

    # 只有明确说坐标/坐标点时，即使没给数字也必须先澄清。
    coordinate = re.search(r"坐标(?:点)?", text)
    if coordinate:
        tail = text[coordinate.end():]
        values = re.match(r"\s*(?:(?:是|为|[:=])\s*)?(" + NUMBER + r")(?:(" + SEPARATOR + r")(" + NUMBER + r"))?(?:(" + SEPARATOR + r")(" + NUMBER + r"))?", tail)
        return values is None or values.group(3) is None or values.group(5) is None

    # 常见“走到100 64/前往100,64”也是明确坐标式移动；只检查紧随动作的数字簇。
    movement = re.search(r"(?:前往|到达|走到|去到|移动到|导航到|去)", text)
    if not movement:
        return False
    tail = text[movement.end():]
    values = re.match(r"\s*(?:(?:位置|地点)\s*)?(" + NUMBER + r")(?:(" + SEPARATOR + r")(" + NUMBER + r"))?(?:(" + SEPARATOR + r")(" + NUMBER + r"))?", tail)
    return values is not None and (values.group(3) is None or values.group(5) is None)
