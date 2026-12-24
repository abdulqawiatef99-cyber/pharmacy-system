"""A square code (QR, ISO/IEC 18004) drawn by the program itself: the address a phone opens, on the PC's screen.

Only what an address needs: bytes, correction level M, versions 1 to 10 (up to 213 characters). No library: the updater
refuses a release with another requirements.txt, and the reader the program already carries (app/web/vendor/zxing-wasm)
reads it back in tests/test_open_by_code.py."""
from __future__ import annotations

# version: (codewords in all, correction codewords in a block, blocks), level M; and where the small squares stand
_SIZES = {1: (26, 10, 1), 2: (44, 16, 1), 3: (70, 26, 1), 4: (100, 18, 2), 5: (134, 24, 2), 6: (172, 16, 4),
          7: (196, 18, 4), 8: (242, 22, 4), 9: (292, 22, 5), 10: (346, 26, 5)}
_SQUARES = {1: (), 2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34), 7: (6, 22, 38), 8: (6, 24, 42),
            9: (6, 26, 46), 10: (6, 28, 50)}
_MASKS = (lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
          lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0,
          lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0)

_EXP = [1] * 512                       # the field of the correction codewords: 2 to a power, modulo 0x11D
for _i in range(1, 512):
    _EXP[_i] = _EXP[_i - 1] << 1 ^ (0x11D if _EXP[_i - 1] & 0x80 else 0)
_LOG = {_EXP[i]: i for i in range(255)}


def _times(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data: list[int], n: int) -> list[int]:
    divisor = [1]
    for i in range(n):
        divisor = [a ^ _times(b, _EXP[i]) for a, b in zip(divisor + [0], [0] + divisor)]
    rest = data + [0] * n
    for i in range(len(data)):
        for j in range(1, n + 1):
            rest[i + j] ^= _times(divisor[j], rest[i])
    return rest[-n:]


def _codewords(text: str) -> tuple[int, list[int]]:
    raw = text.encode("utf-8")
    for version, (total, ec, blocks) in _SIZES.items():
        room = total - ec * blocks
        if 4 + (8 if version < 10 else 16) + 8 * len(raw) <= 8 * room:
            break
    else:
        raise ValueError("too long for one code")
    bits = "0100" + format(len(raw), "08b" if version < 10 else "016b") + "".join(format(b, "08b") for b in raw)
    bits += "0" * min(4, 8 * room - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * ((room - len(data)) // 2 + 1)
    data = data[:room]
    short, parts, at = room // blocks, [], 0
    for i in range(blocks):                       # the last blocks are one codeword longer when the room does not divide
        size = short + (i >= blocks - room % blocks)
        parts.append(data[at:at + size])
        at += size
    checks = [_correction(p, ec) for p in parts]
    out = [p[i] for i in range(short + 1) for p in parts if i < len(p)]
    return version, out + [c[i] for i in range(ec) for c in checks]


def _bch(value: int, bits: int, divisor: int) -> int:
    rest = value << bits
    while rest.bit_length() > bits:
        rest ^= divisor << rest.bit_length() - divisor.bit_length()
    return value << bits | rest


def _penalty(m: list[list[int]]) -> int:
    n, score = len(m), 0
    for rows in (m, [list(c) for c in zip(*m)]):
        for row in rows:
            line, run = "".join(map(str, row)), 1
            for a, b in zip(line, line[1:] + "x"):
                if a == b:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            for mark in ("10111010000", "00001011101"):
                score += 40 * sum(line.startswith(mark, i) for i in range(n - 10))
    score += 3 * sum(m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1] for r in range(n - 1) for c in range(n - 1))
    dark = 100 * sum(map(sum, m)) / (n * n)
    return score + 10 * int(abs(dark - 50) / 5)


def matrix(text: str) -> list[list[int]]:
    """The code of `text` as rows of 0 (light) and 1 (dark), without the light margin (four squares) it needs around it."""
    version, words = _codewords(text)
    n = 17 + 4 * version
    m: list[list[int]] = [[0] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(r: int, c: int, dark) -> None:
        if 0 <= r < n and 0 <= c < n:
            m[r][c], fixed[r][c] = int(dark), True

    for i in range(n):                                             # the two dotted lines
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for row, col in ((3, 3), (3, n - 4), (n - 4, 3)):              # the three big squares with their light border
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                put(row + dr, col + dc, max(abs(dr), abs(dc)) not in (2, 4))
    for row in _SQUARES[version]:
        for col in _SQUARES[version]:
            if (row, col) not in ((6, 6), (6, n - 7), (n - 7, 6)):
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        put(row + dr, col + dc, max(abs(dr), abs(dc)) != 1)
    if version >= 7:
        value = _bch(version, 12, 0x1F25)
        for i in range(18):
            put(n - 11 + i % 3, i // 3, value >> i & 1)
            put(i // 3, n - 11 + i % 3, value >> i & 1)

    def form(mask: int) -> None:                                   # level M (00) and the mask, written twice
        value = _bch(mask, 10, 0x537) ^ 0x5412
        spots = [(8, i) for i in range(6)] + [(8, 7), (8, 8), (7, 8)] + [(i, 8) for i in range(5, -1, -1)]
        for i, (r, c) in enumerate(spots):
            put(r, c, value >> 14 - i & 1)
        for i in range(15):
            put(*((n - 1 - i, 8) if i < 7 else (8, n - 15 + i)), value >> 14 - i & 1)
        put(n - 8, 8, 1)

    form(0)
    bits = iter("".join(format(w, "08b") for w in words))
    up = True
    for right in (c for c in range(n - 1, 0, -2)):
        right -= right <= 6                                        # the dotted column is stepped over
        for r in range(n - 1, -1, -1) if up else range(n):
            for c in (right, right - 1):
                if not fixed[r][c]:
                    m[r][c] = int(next(bits, "0"))
        up = not up

    best = None
    for k, rule in enumerate(_MASKS):
        form(k)
        tried = [[v ^ (not fixed[r][c] and rule(r, c)) for c, v in enumerate(row)] for r, row in enumerate(m)]
        score = _penalty(tried)
        if best is None or score < best[0]:
            best = (score, tried)
    return [[int(v) for v in row] for row in best[1]]


def rows(text: str) -> list[str]:
    """The same for the screen: a string of 0 and 1 for each row."""
    return ["".join(map(str, row)) for row in matrix(text)]
