"""Capture current browser surfaces into a separate, revision-labeled review package.

Run: python tests/package_visual_review.py --output /absolute/path
Use --raw only for captures already made by test_populated_surfaces at --revision.
No historical or regression images are included in the sheets.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import bisect

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SURFACES = {
    'home': ('Media workspace / Home', 'Default; saved production visible'),
    'assets': ('Media workspace / Assets', 'Spatial catalog; resting artwork'),
    'library': ('Media workspace / Library', 'Photographic grid'),
    'projects': ('Media workspace / Projects', 'Saved compilation grid'),
    'portfolio': ('Media workspace / Portfolio', 'Submitted content and earnings'),
    'discovery': ('Home / Create a production', 'Contextual discovery grid'),
    'review': ('Discovery / Review interval', 'Selected source interval'),
    'composition': ('Review / Add to project', 'Two source draft in editor'),
    'delivery': ('Workspace / Deliver', 'Saved production; source poster, not rendered'),
}


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


REVIEW_FPS = 20
REVIEW_SECONDS = 6


def review_source_time(seconds, recorded_duration):
    """Slow the shared recording clock for review, with lead and final holds."""
    return min(1, max(0, (seconds - .5) / 4.5)) * recorded_duration


def package_demos(frames, out, head):
    """Package compositor recordings on one clock, retaining native evidence."""
    labels = {
        'resting': 'Resting artwork to inline', 'inline': 'Inline playback',
        'expansion': 'Shared element expansion', 'backdrop': 'Backdrop during expansion',
        'docking': 'Docking', 'restoration': 'Restoration', 'dismissal': 'Dismissal',
        'cross-source': 'Cross-source compilation', 'browsing-docked': 'Browse while docked',
        'multidirectional': 'Independent discovery rails',
    }
    entries = []
    font = ImageFont.load_default(size=16)
    small_font = ImageFont.load_default(size=13)
    fps = REVIEW_FPS
    for device in ('mobile', 'desktop'):
        recordings = {}
        for name, label in labels.items():
            folder = frames / device / name
            timing = json.loads((folder / 'frames.json').read_text())
            samples = timing['frames']
            if not samples:
                raise ValueError(f'Empty recording: {folder}')
            times = [0.0] + [float(f['time']) for f in samples[1:]]
            if times != sorted(times):
                raise ValueError(f'Nonmonotonic recording: {folder}')
            native = Image.open(folder / samples[0]['file']).size
            recordings[name] = (folder, samples, times, float(timing['duration']), timing['route'], native)
            dest = out / 'demonstrations' / device
            dest.mkdir(parents=True, exist_ok=True)
            width = 390 if device == 'mobile' else 800
            height = round(native[1] * width / native[0])
            # A uniform clock preserves elapsed time even when CDP omits unchanged frames.
            def frame_at(t):
                index = max(0, bisect.bisect_right(times, t) - 1)
                return Image.open(folder / samples[index]['file']).convert('RGB')
            count = REVIEW_SECONDS * fps
            small = [frame_at(review_source_time(i / fps, float(timing['duration']))).resize((width, height), Image.Resampling.LANCZOS)
                     .quantize(colors=128) for i in range(count)]
            small[0].save(dest / (name + '.gif'), save_all=True, append_images=small[1:],
                          duration=round(1000 / fps), loop=0, optimize=False, disposal=2)
            chosen = sorted(set([0, len(small)//2, len(small)-1]))
            sheet = Image.new('RGB', (width * len(chosen), height + 48), '#202624')
            draw = ImageDraw.Draw(sheet)
            for j, i in enumerate(chosen):
                draw.text((j*width+6, 4), f'{label} | {head[:7]}', font=font, fill='white')
                draw.text((j*width+6, 24), f'{device} {native[0]}x{native[1]} | frame {i+1}', font=font, fill='#c9d6d0')
                sheet.paste(small[i], (j*width, 48))
            sheet.save(dest / (name + '.png'))
            entries.append(dict(device=device, name=name, viewport=list(native),
                gif=str((dest / (name+'.gif')).relative_to(out)),
                storyboard=str((dest / (name+'.png')).relative_to(out)),
                native_frames=str((frames / device / name).relative_to(out)),
                route=timing['route'], label=label, captured_frames=len(samples),
                duration_seconds=timing['duration'], animation_seconds=REVIEW_SECONDS,
                fixture='locally generated photographic video; mocked authorized previews'))
        # Every cell starts at t=0. Shorter recordings hold their last frame.
        cell_w = 300 if device == 'mobile' else 480
        native = next(iter(recordings.values()))[-1]
        cell_h = round(cell_w * native[1] / native[0])
        label_h, header, gap = 48, 60, 8
        duration = max(r[3] for r in recordings.values())
        clock = REVIEW_SECONDS * fps
        # One palette lets GIF encoders store only changed regions between frames.
        rows = (len(recordings) + 2) // 3
        swatches = Image.new('RGB', (160 * 3, 120 * rows * 2))
        for i, (folder, samples, times, length, _, _) in enumerate(recordings.values()):
            for j, sample in enumerate((samples[0], samples[-1])):
                im = Image.open(folder / sample['file']).convert('RGB')
                swatches.paste(im.resize((160, 120)), ((i % 3)*160, (i // 3 * 2 + j)*120))
        palette = swatches.quantize(colors=256)
        composite = []
        cache = {}
        for tick in range(clock):
            canvas = Image.new('RGB', (cell_w * 3 + gap * 4,
                header + (cell_h + label_h) * rows + gap * (rows + 1)), '#202624')
            draw = ImageDraw.Draw(canvas)
            draw.text((gap, 3), f'{device.title()} | {native[0]}x{native[1]} | {fps} fps',
                      font=font, fill='white')
            draw.text((gap, 23), f'Commit {head} | {tick/fps:.2f}s',
                      font=small_font, fill='#c9d6d0')
            for i, (name, label) in enumerate(labels.items()):
                folder, samples, times, _, route, _ = recordings[name]
                source_time = review_source_time(tick / fps, duration)
                index = max(0, bisect.bisect_right(times, source_time) - 1)
                if name not in cache or cache[name][0] != index:
                    im = Image.open(folder / samples[index]['file']).convert('RGB')
                    cache[name] = (index, im.resize((cell_w, cell_h), Image.Resampling.LANCZOS))
                x = gap + (i % 3) * (cell_w + gap)
                y = header + gap + (i // 3) * (cell_h + label_h + gap)
                draw.text((x+3, y+1), label, font=font, fill='white')
                draw.text((x+3, y+22), route, font=small_font, fill='#c9d6d0')
                canvas.paste(cache[name][1], (x, y+label_h))
            composite.append(canvas.quantize(palette=palette, dither=Image.Dither.NONE))
        dest = out / f'{device}-animated-contact.gif'
        composite[0].save(dest, save_all=True, append_images=composite[1:],
            duration=round(1000/fps), loop=0, optimize=True, disposal=1)
        entries.append(dict(kind='animated-contact', device=device, viewport=list(native),
            file=dest.name, fps=fps, duration_seconds=clock/fps, commit=head,
            timing='shared clock; final frame held until loop'))
    return entries


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--raw', type=Path, help='Existing raw/populated directory')
    p.add_argument('--revision', help='Required with --raw; exact capture commit')
    p.add_argument('--demos', action='store_true', help='Also capture VIS-09 interaction sequences and GIFs')
    a = p.parse_args()
    head = git('rev-parse', 'HEAD')
    if git('diff', '--name-only', 'HEAD', '--', 'blackbox-portable-dashboard.html',
           'tests/test_visual_contracts.py', 'tests/test_media_first_browser.py',
           'tests/test_vis09.py', 'tests/package_visual_review.py',
           'tests/fixtures/vis-photography'):
        raise SystemExit('Capture source differs from HEAD')
    if a.raw and a.revision != head:
        raise SystemExit('Raw capture revision must equal HEAD')
    out = a.output.resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit('Use an empty output directory to avoid mixing revisions')
    out.mkdir(parents=True, exist_ok=True)
    raw = a.raw
    if not raw:
        capture = out / 'capture'
        env = dict(os.environ, VIS_CAPTURE_OUTPUT=str(capture))
        env.pop('VIS_POPULATED_CAPTURE', None)
        env.pop('VIS_BASELINE_CAPTURE', None)
        env.pop('VIS_RECORD_DIR', None)
        subprocess.run([sys.executable, '-m', 'pytest', '-q',
                        'tests/test_visual_contracts.py::test_populated_surfaces'],
                       cwd=ROOT, env=env, check=True)
        raw = capture / 'populated'
    manifest = {'commit': head, 'fixture': 'vis-photography / mocked authenticated API',
                'capture': 'Chromium viewport; offline fixture, not production',
                'html_git_blob': git('rev-parse', 'HEAD:blackbox-portable-dashboard.html'),
                'surfaces': []}
    font = ImageFont.load_default(size=16)
    for device, size, per_sheet in [('mobile', (390, 844), 3), ('desktop', (1440, 900), 2)]:
        folder = out / device
        folder.mkdir(exist_ok=True)
        frames = []
        for name, (route, state) in SURFACES.items():
            src = raw / device / (name + '.png')
            im = Image.open(src).convert('RGB')
            if im.size != size:
                raise ValueError(f'{src}: unexpected size {im.size}')
            dest = folder / (name + '.png')
            im.save(dest)
            manifest['surfaces'].append(dict(name=name, route=route, state=state,
                viewport=list(size), device=device, file=str(dest.relative_to(out)),
                sha256=digest(dest)))
            frames.append((name, route, state, im))
        for start in range(0, len(frames), per_sheet):
            group = frames[start:start+per_sheet]
            header, gap = 64, 8
            if device == 'mobile':
                canvas = Image.new('RGB', (size[0]*len(group)+gap*(len(group)-1), size[1]+header), '#202624')
            else:
                canvas = Image.new('RGB', (size[0], (size[1]+header)*len(group)+gap*(len(group)-1)), '#202624')
            draw = ImageDraw.Draw(canvas)
            for i, (name, route, state, im) in enumerate(group):
                x = i*(size[0]+gap) if device == 'mobile' else 0
                y = 0 if device == 'mobile' else i*(size[1]+header+gap)
                # Compact labels sit outside the native viewport, never over the UI.
                draw.text((x+8,y+4), f'{name.title()}  |  {head[:7]}  |  {size[0]}x{size[1]}', font=font, fill='white')
                draw.text((x+8,y+23), route, font=font, fill='#c9d6d0')
                draw.text((x+8,y+42), state, font=font, fill='#c9d6d0')
                canvas.paste(im, (x,y+header))
            canvas.save(out / f'{device}-sheet-{start//per_sheet+1}.png')
    if a.demos:
        frames = out / 'capture' / 'demo-frames'
        env = dict(os.environ, VIS09_DEMO_DIR=str(frames))
        env.pop('VIS_CAPTURE_OUTPUT', None)
        env.pop('VIS_RECORD_DIR', None)
        subprocess.run([sys.executable, '-m', 'pytest', '-q',
                        'tests/test_vis09.py::test_vis10_dense_evidence'],
                       cwd=ROOT, env=env, check=True)
        manifest['demonstrations'] = package_demos(frames, out, head)
    (out/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')


if __name__ == '__main__':
    main()
