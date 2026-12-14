"""The flacmn logo for the home screen: the static mark in charcoal, as in flacmn's own logo.svg. "flac" is the
outlined lettering and "mn" the dot matrix, each dot a circle 0.45 of the dot pitch across."""

from __future__ import annotations

import re

import numpy as np
import pygame

FLAC_D = "M80.927 166.036V165.183H80.244V165.004C80.244 164.57 80.289 164.501 80.613 164.501H80.909V163.538C80.792 163.53 80.595 163.521 80.424 163.521C79.597 163.521 79.219 163.922 79.219 164.817V165.183H78.653V166.036H79.219V169.719H80.244V166.036ZM82.572 169.719V163.598H81.547V169.719ZM86.967 169.719V169.54C86.796 169.454 86.742 169.275 86.742 168.832V166.377C86.742 165.55 86.158 165.064 85.142 165.064C84.064 165.064 83.552 165.49 83.426 166.65H84.414C84.477 166.189 84.657 166.019 85.098 166.019C85.52 166.019 85.736 166.189 85.736 166.53C85.736 166.743 85.628 166.863 85.376 166.905L84.45 167.067C83.713 167.195 83.3 167.715 83.3 168.508C83.3 169.327 83.767 169.838 84.522 169.838C85.026 169.838 85.358 169.668 85.763 169.182C85.79 169.429 85.799 169.497 85.862 169.719ZM85.736 168.09C85.736 168.585 85.331 168.986 84.828 168.986C84.522 168.986 84.334 168.772 84.334 168.431C84.334 168.039 84.522 167.86 85.035 167.758C85.448 167.681 85.601 167.63 85.736 167.511ZM91.048 166.803C90.931 165.644 90.284 165.064 89.295 165.064C88.126 165.064 87.434 165.976 87.434 167.511C87.434 169.003 88.082 169.838 89.241 169.838C90.257 169.838 90.886 169.216 91.039 168.065H89.996C89.951 168.542 89.672 168.858 89.277 168.858C88.756 168.858 88.495 168.389 88.495 167.46C88.495 166.547 88.783 166.07 89.34 166.07C89.708 166.07 89.906 166.292 90.005 166.803Z"
FLAC_T = (-78.052086, -162.98334)
MN = [
    (14.374, 6.4843),
    (15.1402, 6.4843),
    (16.6726, 6.4843),
    (17.4387, 6.4843),
    (18.9711, 6.4843),
    (19.7373, 6.4843),
    (21.2696, 6.4843),
    (22.0358, 6.4843),
    (23.5682, 6.4843),
    (24.3343, 6.4843),
    (14.374, 5.7181),
    (15.1402, 5.7181),
    (16.6726, 5.7181),
    (17.4387, 5.7181),
    (18.9711, 5.7181),
    (19.7373, 5.7181),
    (21.2696, 5.7181),
    (22.0358, 5.7181),
    (23.5682, 5.7181),
    (24.3343, 5.7181),
    (14.374, 4.952),
    (15.1402, 4.952),
    (16.6726, 4.952),
    (17.4387, 4.952),
    (18.9711, 4.952),
    (19.7373, 4.952),
    (21.2696, 4.952),
    (22.0358, 4.952),
    (23.5682, 4.952),
    (24.3343, 4.952),
    (14.374, 4.1858),
    (15.1402, 4.1858),
    (16.6726, 4.1858),
    (17.4387, 4.1858),
    (18.9711, 4.1858),
    (19.7373, 4.1858),
    (21.2696, 4.1858),
    (22.0358, 4.1858),
    (23.5682, 4.1858),
    (24.3343, 4.1858),
    (14.374, 3.4196),
    (15.1402, 3.4196),
    (15.9064, 3.4196),
    (16.6726, 3.4196),
    (17.4387, 3.4196),
    (18.2049, 3.4196),
    (18.9711, 3.4196),
    (19.7373, 3.4196),
    (21.2696, 3.4196),
    (22.0358, 3.4196),
    (22.802, 3.4196),
    (23.5682, 3.4196),
    (24.3343, 3.4196),
    (14.374, 2.6534),
    (15.9064, 2.6534),
    (16.6726, 2.6534),
    (17.4387, 2.6534),
    (18.2049, 2.6534),
    (18.9711, 2.6534),
    (21.2696, 2.6534),
    (22.802, 2.6534),
    (23.5682, 2.6534),
]
PITCH = 0.7662
VIEW = (-0.6, -0.6, 26.14, 8.4)  # the mockup's viewBox
SS = 3  # supersampling for smooth edges
CHARCOAL = (0x2E, 0x2E, 0x33)  # charcoal


def _bez(p0, p1, p2, p3, n=8):
    for i in range(1, n + 1):
        t = i / n
        u = 1 - t
        yield (
            u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
            u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
        )


def parse_path(d: str) -> list[list[tuple[float, float]]]:
    """Absolute M, L, H, V, C and Z commands into polygons, one per subpath (enough for this logo)."""
    toks = re.findall(r"[MLHVCZ]|-?\d*\.?\d+(?:e-?\d+)?", d)
    subs, cur, pos, cmd, i = [], [], (0.0, 0.0), None, 0
    while i < len(toks):
        if toks[i] in "MLHVCZ":
            cmd = toks[i]
            i += 1
            if cmd == "Z":
                if cur:
                    subs.append(cur)
                cur = []
                continue
        nums = lambda k: [float(x) for x in toks[i : i + k]]
        if cmd == "M":
            pos = tuple(nums(2))
            i += 2
            if cur:
                subs.append(cur)
            cur = [pos]
            cmd = "L"
        elif cmd == "L":
            pos = tuple(nums(2))
            i += 2
            cur.append(pos)
        elif cmd == "H":
            pos = (nums(1)[0], pos[1])
            i += 1
            cur.append(pos)
        elif cmd == "V":
            pos = (pos[0], nums(1)[0])
            i += 1
            cur.append(pos)
        elif cmd == "C":
            a, b, c, e, f, g = nums(6)
            i += 6
            cur.extend(_bez(pos, (a, b), (c, e), (f, g)))
            pos = (f, g)
        else:
            i += 1
    if cur:
        subs.append(cur)
    return subs


def _mask(size, polys):
    s = pygame.Surface(size)
    s.fill((0, 0, 0))
    out = np.zeros(size, bool)
    for poly in polys:
        if len(poly) < 3:
            continue
        s.fill((0, 0, 0))
        pygame.draw.polygon(s, (255, 255, 255), poly)
        out ^= pygame.surfarray.array_red(s) > 0  # even-odd, so the letter holes stay open
    return out


class Logo:
    def __init__(self, width: float, colour=CHARCOAL):
        self.colour = colour
        self.w = round(width)
        self.h = round(width * VIEW[3] / VIEW[2])
        self.unit = width / VIEW[2]  # pixels per logo unit
        self.img = self._render()

    def _px(self, x, y, ss=1):
        return ((x - VIEW[0]) * self.unit * ss, (y - VIEW[1]) * self.unit * ss)

    def _render(self) -> pygame.Surface:
        size = (self.w * SS, self.h * SS)
        polys = [[self._px(x + FLAC_T[0], y + FLAC_T[1], SS) for x, y in sub] for sub in parse_path(FLAC_D)]
        m = _mask(size, polys)
        s = pygame.Surface(size)
        s.fill((0, 0, 0))
        sw = max(1, round(0.18 * self.unit * SS))
        for p in polys:  # logo.svg's 0.18-unit stroke, with round joins
            pygame.draw.lines(s, (255, 255, 255), True, p, sw)
            for q in p:
                pygame.draw.circle(s, (255, 255, 255), q, sw / 2)
        for x, y in MN:  # the "mn" dots
            pygame.draw.circle(s, (255, 255, 255), self._px(x, y, SS), 0.45 * PITCH * self.unit * SS)
        m |= pygame.surfarray.array_red(s) > 0
        s = pygame.surfarray.make_surface(np.repeat(m[:, :, None].astype(np.uint8) * 255, 3, 2))
        cover = pygame.surfarray.array_red(pygame.transform.smoothscale(s, (self.w, self.h)))  # edge coverage
        img = pygame.Surface((self.w, self.h), pygame.SRCALPHA)
        img.fill((*self.colour, 255))  # the exact colour; only the alpha is smoothed
        pygame.surfarray.pixels_alpha(img)[:] = cover
        return img

    def draw(self, surf: pygame.Surface, x: float, y: float, t: float = 0):
        surf.blit(self.img, (round(x), round(y)))
