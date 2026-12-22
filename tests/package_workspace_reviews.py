"""Build issue-specific, revision-bound browser review sheets from real interactions.

Run from a clean commit: python tests/package_workspace_reviews.py --output /absolute/path
Native screenshots and screencasts stay in the output capture directory.
"""
import argparse
import bisect
import json
import os
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont
from package_visual_review import ROOT, git, digest, REVIEW_FPS, REVIEW_SECONDS, review_source_time

SCENES = {
    'home': ['home-overview', 'creative-intent', 'library-entry', 'resume-project'],
    'assets': ['spatial-browse', 'rail-navigation', 'preview-and-dock', 'restore', 'grid-progressive-browse'],
    'library': ['library-overview', 'curated-references', 'return-to-media', 'return-to-timeline'],
    'projects': ['projects-overview', 'open-revision', 'scrub-split-reorder-zoom', 'trim-and-insert',
                 'switch-and-restore', 'reload-recovery', 'prepare-delivery'],
    'portfolio': ['portfolio-overview', 'inventory-search', 'local-lifecycle', 'delivery-handoff'],
}
SIZES = {'mobile': (390, 844), 'desktop': (1440, 900)}
# Prefer a settled view of the tab itself for the static contact, even when
# the recorded action ends in another workspace.
OVERVIEWS = {
    'home': ('home-overview', -1),
    'assets': ('spatial-browse', -1),
    'library': ('library-overview', -1),
    'projects': ('projects-overview', -1),
    'portfolio': ('portfolio-overview', -1),
}


def package(out, head, capture_root=None):
    capture_root = capture_root or out / 'capture'
    font = ImageFont.load_default(size=16)
    small = ImageFont.load_default(size=13)
    manifest = dict(commit=head, packager_commit=git('rev-parse', 'HEAD'),
                    fixture='offline photographic fixtures; mocked authorized APIs',
                    capture='Chromium CDP interaction frames; native viewport screenshots',
                    qualification='Browser emulation, not physical-device acceptance', tabs={})
    for tab, scenes in SCENES.items():
        tab_dir = out / tab
        tab_dir.mkdir()
        manifest['tabs'][tab] = {}
        for device, size in SIZES.items():
            recordings = []
            for scene in scenes:
                folder = capture_root / device / tab / scene
                timing = json.loads((folder / 'frames.json').read_text())
                samples = timing['frames']
                times = [float(s['time']) for s in samples]
                if not samples or times != sorted(times):
                    raise ValueError(f'Invalid recording {folder}')
                native = Image.open(folder / samples[-1]['file']).size
                if native != size:
                    raise ValueError(f'{folder}: {native} != {size}')
                final = tab_dir / f'{device}-{scene}.png'
                Image.open(folder / samples[-1]['file']).convert('RGB').save(final)
                recordings.append((scene, folder, samples, times, timing['duration']))
            width = 300 if device == 'mobile' else 480
            height = round(width * size[1] / size[0])
            cols = 3 if device == 'mobile' and len(scenes) % 3 == 0 else 2
            rows = (len(scenes) + cols - 1) // cols
            gap, header, label = 8, 56, 27
            dimensions = (cols*(width+gap)+gap, header+rows*(height+label+gap)+gap)

            def sheet(images, tick=None, captions=None):
                captions = captions or scenes
                height_needed = header+((len(images)+cols-1)//cols)*(height+label+gap)+gap
                canvas = Image.new('RGB', (dimensions[0], height_needed), '#202624')
                draw = ImageDraw.Draw(canvas)
                draw.text((gap, 3), f'{tab.title()} | {device} {size[0]}x{size[1]}', font=font, fill='white')
                draw.text((gap, 24), f'{head}'+(f' | {tick:.2f}s' if tick is not None else ' | final states'),
                          font=small, fill='#c9d6d0')
                for i, (scene, im) in enumerate(zip(captions, images)):
                    x = gap+(i % cols)*(width+gap)
                    y = header+(i // cols)*(height+label+gap)
                    draw.text((x+3, y+2), scene, font=small, fill='white')
                    canvas.paste(im.resize((width, height), Image.Resampling.LANCZOS), (x, y+label))
                return canvas

            finals = [Image.open(f / s[-1]['file']).convert('RGB') for _, f, s, _, _ in recordings]
            overview_scene, overview_index = OVERVIEWS[tab]
            _, folder, samples, _, _ = next(r for r in recordings if r[0] == overview_scene)
            overview = Image.open(folder / samples[overview_index]['file']).convert('RGB')
            overview.save(tab_dir / f'{device}-overview.png')
            static = tab_dir / f'{device}-static.png'
            sheet(finals).save(static)
            # Give each review loop time to be inspected in a mobile GitHub view.
            # Map the recorded shared clock into 4.5 seconds of motion, with
            # a lead-in and final hold. Shorter scenes hold their final frame.
            fps = REVIEW_FPS
            duration = max(r[4] for r in recordings)
            ticks = REVIEW_SECONDS * fps
            palette = sheet(finals).resize((240, max(120, 120*rows))).quantize(colors=256)
            cache, frames = {}, []
            for tick in range(ticks):
                source_time = review_source_time(tick/fps, duration)
                images = []
                for scene, folder, samples, times, _ in recordings:
                    idx = max(0, bisect.bisect_right(times, source_time)-1)
                    if scene not in cache or cache[scene][0] != idx:
                        im = Image.open(folder / samples[idx]['file']).convert('RGB')
                        cache[scene] = (idx, im.resize((width, height), Image.Resampling.LANCZOS))
                    images.append(cache[scene][1])
                frames.append(sheet(images, tick/fps).quantize(palette=palette, dither=Image.Dither.NONE))
            animated = tab_dir / f'{device}-animated.gif'
            frames[0].save(animated, save_all=True, append_images=frames[1:], duration=50,
                           loop=0, optimize=True, disposal=1)
            manifest['tabs'][tab][device] = dict(viewport=list(size), fps=fps,
                animation_seconds=REVIEW_SECONDS, animation_timing='0.5s lead, 4.5s recorded motion, 1s hold',
                scenes=[dict(name=n, duration_seconds=d, captured_frames=len(s),
                             screenshot=f'{tab}/{device}-{n}.png') for n, _, s, _, d in recordings],
                static=str(static.relative_to(out)), animated=str(animated.relative_to(out)))
    manifest['comparisons'] = {}
    for device, size in SIZES.items():
        width = 240 if device == 'mobile' else 480
        height = round(width * size[1] / size[0])
        gap, header, label, cols = 10, 52, 24, 3
        canvas = Image.new('RGB', (cols*(width+gap)+gap, header+2*(height+label+gap)+gap), '#202624')
        draw = ImageDraw.Draw(canvas)
        draw.text((gap, 4), f'Five workspaces | {device} {size[0]}x{size[1]}', font=font, fill='white')
        draw.text((gap, 26), head, font=small, fill='#c9d6d0')
        for i, tab in enumerate(SCENES):
            x, y = gap+(i%cols)*(width+gap), header+(i//cols)*(height+label+gap)
            draw.text((x+3, y+3), tab.title(), font=small, fill='white')
            with Image.open(out/tab/f'{device}-overview.png') as image:
                canvas.paste(image.convert('RGB').resize((width, height), Image.Resampling.LANCZOS), (x, y+label))
        path = out/f'{device}-five-workspaces.png'
        canvas.save(path)
        manifest['comparisons'][device] = str(path.relative_to(out))
    manifest['files'] = {str(p.relative_to(out)): digest(p)
                         for p in sorted(out.rglob('*')) if p.is_file() and p.suffix in ('.png', '.gif')
                         and 'capture' not in p.relative_to(out).parts}
    (out/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if git('status', '--porcelain'):
        raise SystemExit('Capture requires a clean committed checkout')
    out = args.output.resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit('Use an empty output directory')
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, WORKSPACE_REVIEW_FRAMES=str(out/'capture'))
    subprocess.run([sys.executable, '-m', 'pytest', '-q',
                    'tests/test_workspace_reviews.py::test_workspace_review_capture'],
                   cwd=ROOT, env=env, check=True)
    package(out, git('rev-parse', 'HEAD'))


if __name__ == '__main__':
    main()
