// A QR code of a short text, as rows of true (dark) and false: the Devices page draws one, so a phone
// being set up opens the Get page by its camera. Byte mode, error correction M, versions 1 to 10
// (213 bytes). No DOM here, so node can test it (server/test_web.mjs).

const EC_PER_BLOCK = [10, 16, 26, 18, 24, 16, 18, 22, 22, 26];
const BLOCKS = [1, 1, 1, 2, 2, 4, 4, 4, 5, 5];
const CODEWORDS = [26, 44, 70, 100, 134, 172, 196, 242, 292, 346];
const ALIGN = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]];

// Multiplication in GF(256) by the QR code's polynomial.
function times(a, b) {
  let out = 0;
  for (let i = 7; i >= 0; i--) out = (out << 1) ^ ((out >>> 7) * 0x11d) ^ (((b >>> i) & 1) * a);
  return out;
}

function correction(data, count) {
  const divisor = [...new Array(count - 1).fill(0), 1];
  let root = 1;
  for (let i = 0; i < count; i++) {
    for (let j = 0; j < count; j++) divisor[j] = times(divisor[j], root) ^ (divisor[j + 1] ?? 0);
    root = times(root, 2);
  }
  const left = new Array(count).fill(0);
  for (const byte of data) {
    const factor = byte ^ left.shift();
    left.push(0);
    divisor.forEach((d, i) => { left[i] ^= times(d, factor); });
  }
  return left;
}

function codewords(bytes, v) {
  const blocks = BLOCKS[v - 1];
  const ec = EC_PER_BLOCK[v - 1];
  const room = CODEWORDS[v - 1] - blocks * ec;
  const bits = [];
  const put = (value, n) => { for (let i = n - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
  put(4, 4);
  put(bytes.length, v < 10 ? 8 : 16);
  for (const b of bytes) put(b, 8);
  put(0, Math.min(4, room * 8 - bits.length));
  while (bits.length % 8) bits.push(0);
  const data = [];
  for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(""), 2));
  for (let pad = 0xec; data.length < room; pad ^= 0xec ^ 0x11) data.push(pad);
  // The later blocks are a byte longer where the data doesn't divide evenly; all are interleaved.
  const short = Math.floor(room / blocks);
  const long = blocks - (room % blocks);
  const parts = [];
  for (let i = 0, at = 0; i < blocks; i++) {
    const part = data.slice(at, at += short + (i < long ? 0 : 1));
    parts.push({ part, ec: correction(part, ec) });
  }
  const out = [];
  for (let i = 0; i <= short; i++) for (const p of parts) if (i < p.part.length) out.push(p.part[i]);
  for (let i = 0; i < ec; i++) for (const p of parts) out.push(p.ec[i]);
  return out;
}

const MASKS = [
  (x, y) => (x + y) % 2, (x, y) => y % 2, (x) => x % 3, (x, y) => (x + y) % 3,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2, (x, y) => ((x * y) % 2) + ((x * y) % 3),
  (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2,
];

// How hard a mask makes the code to read: long runs, 2×2 squares, false finders, too dark or light.
function penalty(grid) {
  const n = grid.length;
  let score = 0;
  let dark = 0;
  const lines = [grid, grid.map((_, x) => grid.map((row) => row[x]))];
  for (const way of lines) {
    for (const line of way) {
      for (let i = 0, run = 1; i < n; i++, run++) {
        if (line[i] !== line[i + 1]) {
          if (run >= 5) score += run - 2;
          run = 0;
        }
      }
      const text = `0000${line.map(Number).join("")}0000`;
      for (let i = 0; i < text.length; i++) {
        if (text.startsWith("10111010000", i) || text.startsWith("00001011101", i)) score += 40;
      }
    }
  }
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      dark += grid[y][x];
      if (x && y && grid[y][x] === grid[y - 1][x] && grid[y][x] === grid[y][x - 1] && grid[y][x] === grid[y - 1][x - 1]) score += 3;
    }
  }
  return score + Math.floor(Math.abs(dark * 20 - n * n * 10) / (n * n)) * 10;
}

export function qr(text) {
  const bytes = [...new TextEncoder().encode(text)];
  const v = CODEWORDS.findIndex((all, i) => all - BLOCKS[i] * EC_PER_BLOCK[i] - (i < 9 ? 2 : 3) >= bytes.length) + 1;
  if (!v) return null;
  const n = v * 4 + 17;
  const grid = Array.from({ length: n }, () => new Array(n).fill(false));
  const fixed = Array.from({ length: n }, () => new Array(n).fill(false));
  const set = (x, y, on) => {
    if (x < 0 || y < 0 || x >= n || y >= n) return;
    grid[y][x] = Boolean(on);
    fixed[y][x] = true;
  };
  for (let i = 0; i < n; i++) {
    set(6, i, i % 2 === 0);
    set(i, 6, i % 2 === 0);
  }
  for (const [cx, cy] of [[3, 3], [n - 4, 3], [3, n - 4]]) {
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -4; dx <= 4; dx++) {
        const far = Math.max(Math.abs(dx), Math.abs(dy));
        set(cx + dx, cy + dy, far !== 2 && far !== 4);
      }
    }
  }
  const at = ALIGN[v - 1];
  at.forEach((cx, i) => at.forEach((cy, j) => {
    if ((!i && !j) || (!i && j === at.length - 1) || (i === at.length - 1 && !j)) return; // a finder is there
    for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) set(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
  }));
  const format = (mask) => {
    let rest = mask; // error correction M is 00, so the mask is all of it
    for (let i = 0; i < 10; i++) rest = (rest << 1) ^ ((rest >>> 9) * 0x537);
    const bits = ((mask << 10) | rest) ^ 0x5412;
    const bit = (i) => (bits >>> i) & 1;
    for (let i = 0; i <= 5; i++) set(8, i, bit(i));
    set(8, 7, bit(6));
    set(8, 8, bit(7));
    set(7, 8, bit(8));
    for (let i = 9; i < 15; i++) set(14 - i, 8, bit(i));
    for (let i = 0; i < 8; i++) set(n - 1 - i, 8, bit(i));
    for (let i = 8; i < 15; i++) set(8, n - 15 + i, bit(i));
    set(8, n - 8, true);
  };
  format(0);
  if (v >= 7) {
    let rest = v;
    for (let i = 0; i < 12; i++) rest = (rest << 1) ^ ((rest >>> 11) * 0x1f25);
    const bits = (v << 12) | rest;
    for (let i = 0; i < 18; i++) {
      set(n - 11 + (i % 3), Math.floor(i / 3), (bits >>> i) & 1);
      set(Math.floor(i / 3), n - 11 + (i % 3), (bits >>> i) & 1);
    }
  }
  const words = codewords(bytes, v);
  let i = 0;
  for (let right = n - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5; // the timing column
    for (let step = 0; step < n; step++) {
      for (const x of [right, right - 1]) {
        const y = ((right + 1) & 2) === 0 ? n - 1 - step : step;
        if (fixed[y][x]) continue;
        grid[y][x] = i < words.length * 8 && Boolean((words[i >>> 3] >>> (7 - (i & 7))) & 1);
        i += 1;
      }
    }
  }
  const flip = (mask) => {
    for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (!fixed[y][x] && MASKS[mask](x, y) === 0) grid[y][x] = !grid[y][x];
  };
  let best = 0;
  let least = Infinity;
  for (let mask = 0; mask < 8; mask++) {
    flip(mask);
    format(mask);
    const score = penalty(grid);
    if (score < least) [best, least] = [mask, score];
    flip(mask); // off again
  }
  flip(best);
  format(best);
  return grid;
}
