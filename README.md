# ttf2psp
A simple script to convert .ttf fonts into pixel font packs for Pixel Studio.

Usage

```bash
# Basic conversion (ASCII characters, pixel mode, auto uppercase alignment)
python ttf2psp.py myfont.ttf output.zip --pixel-mode --fix-height auto --crop

# With a Chinese character list
python ttf2psp.py myfont.ttf output.zip --char-list chinese.txt --pixel-mode --crop

# Fine-tune descenders
python ttf2psp.py myfont.ttf output.zip --shift "gjpqy:5,j:8" --crop

# Fixed-width font
python ttf2psp.py myfont.ttf output.zip --fixed-width auto --pixel-mode
```

Parameters

· --font-size Font size, default 48
· --pixel-mode Enable pixel mode (no anti-aliasing)
· --fix-height auto Auto-align uppercase letters to equal height
· --crop Remove top blank space
· --shift "gjpqy:5,j:-3" Positive = move down, negative = move up
· --char-list file.txt Custom character list (one character per line)
· --fixed-width auto Fixed-width mode
· --max-size N Limit max canvas side length

Output

· output.zip Import into Pixel Studio
· debug_all_chars.png Preview image

Install Dependencies

```bash
pip install pillow fonttools
```

That's all.