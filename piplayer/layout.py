"""The canvas: H is 320 units, W follows the screen."""

W, H = 480, 320


def set_width(w: float):
    """Lay out at this many units across (H stays 320), so a wider screen than 3:2 (the deck's 800 x 480 is 5:3) is
    filled rather than letterboxed. Every screen reads W when it draws."""
    global W
    W = max(480, round(w))
