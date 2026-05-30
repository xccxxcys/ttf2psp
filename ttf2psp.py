#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import sys
try:
    from PIL import Image, ImageFont, ImageDraw
except ImportError:
    print("错误：缺少 Pillow 库。请执行：pip install pillow")
    sys.exit(1)
try:
    from fontTools.ttLib import TTFont
except ImportError:
    print("错误：缺少 fonttools 库。请执行：pip install fonttools")
    sys.exit(1)

import json, uuid, base64, zipfile, tempfile, os, argparse
from io import BytesIO


# ───────────────── 工具函数 ─────────────────

def get_supported_chars(ttf_path, char_list):
    """返回字体支持的字符列表（过滤掉不支持的）"""
    try:
        font = TTFont(ttf_path)
        cmap = font.getBestCmap()
        font.close()
        all_chars = {chr(code) for code in cmap.keys()
                     if chr(code).isprintable() or chr(code) == ' '}
    except:
        all_chars = set()
    if char_list:
        return [c for c in char_list if c in all_chars]
    return sorted(c for c in all_chars if c.isprintable() or c == ' ')


def get_metrics(font):
    """获取字体度量（ascent, descent）"""
    try:
        return font.getmetrics()
    except:
        bbox = font.getbbox("Ay")
        if bbox:
            ascent = -bbox[1]
            descent = bbox[3] - bbox[1] - ascent
            return ascent, descent
        return font.size, font.size // 4


def to_pixel_alpha(img):
    """将 RGBA 图像二值化：alpha > 128 → 255，其余为 0"""
    alpha = img.split()[3].point(lambda p: 255 if p > 128 else 0, mode='L')
    return Image.merge('RGBA', (Image.new('L', img.size, 0),) * 3 + (alpha,))


def image_to_base64(img):
    """将 PIL 图像转为 Base64 编码的 PNG 字符串"""
    buf = BytesIO()
    img.save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def create_frame(name, b64):
    """生成 Pixel Studio 格式的帧数据"""
    history = {"Actions": [], "Index": 0, "_source": b64}
    layer = {
        "Id": str(uuid.uuid4()), "Name": name, "Transparency": 1.0,
        "Hidden": False, "Linked": False, "Outline": 0, "Lock": 0,
        "Sx": 0, "Sy": 0, "Version": 1,
        "_historyJson": json.dumps(history, separators=(',', ':'))
    }
    return {
        "Id": str(uuid.uuid4()), "Delay": 0.3,
        "Layers": [layer],
        "LayerGroups": [], "ActiveLayerIndex": 0
    }


# ───────────────── 字符渲染 ─────────────────

def render_char(ch, font_path, font_size, pixel_mode, normalize,
                fix_case, case_height, target_width=None):
    """渲染单个字符，返回 (PIL.Image, baseline)"""
    font = ImageFont.truetype(font_path, font_size)
    bbox = font.getbbox(ch)
    if not bbox:
        return None, None
    width = bbox[2] - bbox[0]
    if width <= 0:
        return None, None

    # ── 非归一化模式：精确裁剪，基线视为图像高度（简单处理） ──
    if not normalize:
        height = bbox[3] - bbox[1]
        img = Image.new('RGBA', (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.text((-bbox[0], -bbox[1]), ch, font=font, fill=(0, 0, 0, 255))
        if pixel_mode:
            img = to_pixel_alpha(img)
        if target_width and img.width != target_width:
            new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
            new_img.paste(img, (0, 0))
            img = new_img
        return img, height

    # ── 归一化模式：使用 ascent/descent 对齐基线 ──
    ascent, descent = get_metrics(font)
    base_h = ascent + descent
    crop_h = bbox[3] - bbox[1]
    cropped = Image.new('RGBA', (width, crop_h), (0, 0, 0, 0))
    draw_c = ImageDraw.Draw(cropped)
    draw_c.text((-bbox[0], -bbox[1]), ch, font=font, fill=(0, 0, 0, 255))

    # 大写拉伸
    if fix_case and ch.isupper():
        target_h = case_height
        if target_h and target_h != crop_h:
            scale = target_h / crop_h
            new_width = int(width * scale)
            scaled = cropped.resize((new_width, target_h), Image.NEAREST)
            canvas = Image.new('RGBA', (new_width, base_h), (0, 0, 0, 0))
            base_y_in_scaled = -bbox[1] * scale
            y_off = int(ascent - base_y_in_scaled)
            y_off = max(0, min(y_off, base_h - target_h))
            canvas.paste(scaled, (0, y_off), scaled)
            img = canvas
            if pixel_mode:
                img = to_pixel_alpha(img)
            if target_width and img.width != target_width:
                new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
                new_img.paste(img, (0, 0))
                img = new_img
            return img, ascent

    # 常规字符
    total_h = base_h
    canvas = Image.new('RGBA', (width, total_h), (0, 0, 0, 0))
    y_off = ascent + bbox[1]
    y_off = max(0, min(y_off, total_h - crop_h))
    canvas.paste(cropped, (0, y_off), cropped)
    img = canvas

    if pixel_mode:
        img = to_pixel_alpha(img)
    if target_width and img.width != target_width:
        new_img = Image.new('RGBA', (target_width, img.height), (0, 0, 0, 0))
        new_img.paste(img, (0, 0))
        img = new_img

    return img, ascent


# ───────────────── 参数解析 ─────────────────

def parse_fix_height(arg):
    """解析 --fix-height 参数，返回 (fix_case, case_height)"""
    parts = arg.split(',')
    case_part = parts[0].strip() if parts else ''
    fix_case = False
    case_height = None
    if case_part:
        if case_part.lower() == 'auto':
            fix_case = True
        elif case_part.isdigit():
            v = int(case_part)
            if 4 <= v <= 64:
                fix_case = True
                case_height = v
    return fix_case, case_height


def parse_shifts(arg):
    """解析 --shift 参数，返回 {字符: 偏移} 字典。支持批量如 'gjpqy:5' """
    if not arg:
        return {}
    shifts = {}
    for item in arg.split(','):
        if ':' in item:
            key, val = item.split(':', 1)
            try:
                offset = int(val.strip())
            except ValueError:
                print(f"警告：无效的偏移值 '{item}'，已忽略")
                continue
            key = key.strip()
            if len(key) == 1:
                shifts[key] = offset
            else:
                for ch in key:
                    shifts[ch] = offset
        else:
            print(f"警告：格式无效 '{item}'，应如 'g:5'")
    return shifts


# ───────────────── ZIP 打包 ─────────────────

def generate_zip(images, out_path, font_name, max_size, crop=False, shifts=None):
    """将所有字符帧打包为 PSP 字体 ZIP 文件"""
    if not images:
        return False
    if shifts is None:
        shifts = {}

    # 1. 裁剪顶部透明区域
    if crop:
        print("开始裁剪顶部透明区域...")
        cropped = []
        for name, img, bl in images:
            bbox = img.getbbox()
            if bbox:
                top_cut = bbox[1]
                if top_cut > 0:
                    old_h = img.height
                    img = img.crop((0, top_cut, img.width, img.height))
                    new_bl = bl - top_cut
                    print(f"  '{name}': 切除上方 {top_cut}px，高度 {old_h}→{img.height}，基线 {new_bl}")
                else:
                    new_bl = bl
                    print(f"  '{name}': 顶部已无空白")
            else:
                img = Image.new('RGBA', (1, 1), (0, 0, 0, 0))
                new_bl = 0
                print(f"  '{name}': 全透明，占位")
            cropped.append((name, img, new_bl))
        images = cropped

    # 2. 计算最终画布尺寸（考虑用户偏移）
    baselines = [bl for _, _, bl in images]
    target_bl = max(baselines)
    # 计算每个字符粘贴后的实际底部 Y
    max_bottom = 0
    for name, img, bl in images:
        user_shift = shifts.get(name, 0)
        y_off = target_bl - bl + user_shift
        bottom = y_off + img.height
        if bottom > max_bottom:
            max_bottom = bottom
    final_h = max(max_bottom, max(img.height for _, img, _ in images))
    final_w = max(img.width for _, img, _ in images)

    # 3. 可选缩放
    if max_size and max(final_w, final_h) > max_size:
        scale = max_size / max(final_w, final_h)
        final_w = int(final_w * scale)
        final_h = int(final_h * scale)
        target_bl = int(target_bl * scale)
        new_images = []
        for name, img, bl in images:
            new_w = int(img.width * scale)
            new_h = int(img.height * scale)
            resized = img.resize((new_w, new_h), Image.NEAREST)
            new_images.append((name, resized, int(bl * scale)))
        images = new_images

    print(f"最终画布 {final_w}×{final_h}，基线 {target_bl}")

    # 4. 生成帧（左对齐 + 基线对齐 + 用户偏移）
    final_frames = []
    for name, img, bl in images:
        canvas = Image.new('RGBA', (final_w, final_h), (0, 0, 0, 0))
        y_off = target_bl - bl + shifts.get(name, 0)
        canvas.paste(img, (0, y_off))   # 左对齐，y_off 可正可负
        final_frames.append((name, canvas))

    # 5. 空格占位帧
    existing_names = {n for n, _ in final_frames}
    if " " not in existing_names and "SPACE" not in existing_names:
        space_img = Image.new('RGBA', (final_w, final_h), (0, 0, 0, 0))
        final_frames.insert(0, (" ", space_img))

    # 6. 预览图
    preview = Image.new('RGBA', (final_w * len(final_frames), final_h), (255, 255, 255, 255))
    for i, (_, img) in enumerate(final_frames):
        preview.paste(img, (i * final_w, 0))
    preview.save("debug_all_chars.png")
    print("预览图已保存 debug_all_chars.png")

    # 7. 封装帧
    frames = [create_frame(name, image_to_base64(img)) for name, img in final_frames]

    # 8. PSP 数据结构 (v2)
    data = {
        "Version": 2,
        "Id": str(uuid.uuid4()),
        "Name": font_name,
        "Width": final_w,
        "Height": final_h,
        "Type": 2,
        "Clips": [{
            "Name": "Untitled",
            "Frames": frames,
            "LayerGroups": [],
            "ActiveLayerIndex": 0
        }],
        "Background": False,
        "BackgroundColor": {"r": 0, "g": 0, "b": 0, "a": 0},
        "TileMode": False,
        "TileFade": 50,
        "ActiveClipIndex": 0
    }
    json_str = json.dumps(data, separators=(',', ':'))
    with tempfile.NamedTemporaryFile(mode='w', suffix='.psp', delete=False,
                                     encoding='utf-8') as tmp:
        tmp.write(json_str)
        tmp_path = tmp.name

    out_path = out_path if out_path.lower().endswith('.zip') else out_path + '.zip'
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.write(tmp_path, f"{font_name}.psp")
    os.unlink(tmp_path)

    print(f"生成成功：{out_path}，尺寸 {final_w}×{final_h}，共 {len(frames)} 字符")
    return True


# ───────────────── 主流程 ─────────────────

def ttf_to_psp(ttf_path, out_zip, font_size=48, font_name="Custom Font",
               charset="ascii", char_list_file=None, pixel_mode=False,
               normalize=True, max_size=None, fix_height=None,
               crop=False, shifts=None, fixed_width=None):
    """主转换函数"""
    if not os.path.isfile(ttf_path):
        print(f"字体文件不存在: {ttf_path}")
        return

    # 解析大写拉伸参数
    fix_case = case_height = None
    if fix_height:
        fix_case, case_height = parse_fix_height(fix_height)

    # 构建字符列表
    if char_list_file:
        with open(char_list_file, 'r', encoding='utf-8') as f:
            chars = [line.strip() for line in f if line.strip()]
    elif charset == "ascii":
        chars = list('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 '
                     '!"#$%&\'()*+,-./:;<=>?@[\\]^_`{|}~')
    else:
        chars = list('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789')
    if len(chars) > 5000:
        chars = chars[:5000]  # 防止字符过多

    supported = get_supported_chars(ttf_path, chars)
    if not supported:
        print("没有支持的字符")
        return

    # 自动大写高度检测
    effective_case_height = case_height
    if fix_case and effective_case_height is None:
        try:
            font = ImageFont.truetype(ttf_path, font_size)
            max_h = 0
            for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                bb = font.getbbox(c)
                if bb:
                    max_h = max(max_h, bb[3] - bb[1])
            effective_case_height = max(4, min(64, max_h))
            print(f"自动检测大写高度：{effective_case_height}")
        except:
            effective_case_height = font_size

    # 等宽预处理
    target_width = None
    if fixed_width == 'auto':
        temp_imgs = []
        for ch in supported[:50]:   # 抽样检测提高速度
            img, _ = render_char(ch, ttf_path, font_size, pixel_mode, normalize,
                                 False, None)
            if img:
                temp_imgs.append(img)
        target_width = max(img.width for img in temp_imgs) if temp_imgs else 1
        print(f"自动等宽：{target_width} px")
    elif isinstance(fixed_width, int) and fixed_width > 0:
        target_width = fixed_width
        print(f"手动等宽：{target_width} px")

    # 渲染所有字符
    print(f"开始渲染 {len(supported)} 个字符，字号 {font_size}...")
    images = []
    for i, ch in enumerate(supported, 1):
        print(f"\r[{i}/{len(supported)}] {ch}", end='', flush=True)
        img, baseline = render_char(ch, ttf_path, font_size, pixel_mode, normalize,
                                    fix_case, effective_case_height, target_width)
        if img:
            images.append((ch, img, baseline))
        else:
            print(f"\n  警告：'{ch}' 渲染失败，已跳过")
    print()

    if not images:
        print("没有成功渲染的字符")
        return

    generate_zip(images, out_zip, font_name, max_size, crop=crop, shifts=shifts)


# ───────────────── 命令行入口 ─────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TTF → PSP 像素字体转换工具")
    parser.add_argument('ttf_file', help='输入的 TTF 字体文件')
    parser.add_argument('output_zip', help='输出的 ZIP 文件')
    parser.add_argument('--font-size', type=int, default=48, help='渲染字号（默认 48）')
    parser.add_argument('--font-name', default='Custom Font', help='在 Pixel Studio 中显示的字体名称')
    parser.add_argument('--charset', choices=['ascii', 'none'], default='ascii',
                        help='字符集模式（默认 ascii）')
    parser.add_argument('--char-list', help='自定义字符列表文件（每行一个字符），可用于中文')
    parser.add_argument('--pixel-mode', action='store_true', help='启用像素模式（无抗锯齿）')
    parser.add_argument('--no-normalize', action='store_false', dest='normalize',
                        help='关闭基线对齐（精确裁剪模式）')
    parser.add_argument('--fix-height', help='大写拉伸：auto 自动检测，或直接指定高度如 48')
    parser.add_argument('--shift', type=str, help='垂直平移字符，如 "gjpqy:5,j:-3"')
    parser.add_argument('--max-size', type=int, help='强制缩放画布最大边长')
    parser.add_argument('--crop', action='store_true', help='裁剪顶部透明区域')
    parser.add_argument('--fixed-width', type=str, default=None,
                        help='"auto" 自动检测最大宽度，或指定像素值，使所有字符等宽（左对齐）')
    args = parser.parse_args()

    # 解析 shifts
    shifts = parse_shifts(args.shift)

    # 解析 fixed_width
    fixed_width_val = None
    if args.fixed_width:
        if args.fixed_width.lower() == 'auto':
            fixed_width_val = 'auto'
        else:
            try:
                fixed_width_val = int(args.fixed_width)
            except ValueError:
                print("错误：--fixed-width 参数必须为 'auto' 或整数")
                sys.exit(1)

    ttf_to_psp(args.ttf_file, args.output_zip, args.font_size, args.font_name,
               args.charset, args.char_list, args.pixel_mode,
               args.normalize, args.max_size, args.fix_height,
               crop=args.crop, shifts=shifts, fixed_width=fixed_width_val)