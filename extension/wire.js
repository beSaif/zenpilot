// Native messaging framing (docs/design/protocol.md, "Framing"): at most 1 MB per message, larger ones
// go as {"type":"chunk","of","seq","last","data"} where data is a base64 slice of the message's UTF-8 JSON.
const Wire = (() => {
  const MAX = 1024 * 1024;
  const SLICE = 3 * 240 * 1024; // bytes per chunk; a multiple of 3, so each slice's base64 has no padding

  function toB64(bytes) {
    let s = "";
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }

  function fromB64(b64) {
    const s = atob(b64);
    const out = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
    return out;
  }

  // The message itself if it fits, else its chunks. `of` names the chunk set (the message id when it has one).
  function frame(msg, of) {
    const bytes = new TextEncoder().encode(JSON.stringify(msg));
    if (bytes.length < MAX) return [msg];
    const out = [];
    for (let at = 0, seq = 0; at < bytes.length; at += SLICE, seq++) {
      const data = toB64(bytes.subarray(at, at + SLICE));
      out.push({ type: "chunk", of: msg.id || of, seq, last: at + SLICE >= bytes.length, data });
    }
    return out;
  }

  // Joins chunk sets. push() returns a whole message, or null while a set is incomplete.
  class Joiner {
    constructor(limit = 64 * MAX) { this.sets = new Map(); this.limit = limit; }

    push(msg) {
      if (!msg || msg.type !== "chunk") return msg;
      const set = this.sets.get(msg.of) || { parts: [], size: 0 };
      set.parts[msg.seq] = msg.data;
      set.size += msg.data.length;
      if (set.size > this.limit) { this.sets.delete(msg.of); throw new Error(`chunked message ${msg.of} is too big`); }
      this.sets.set(msg.of, set);
      if (!msg.last) return null;
      this.sets.delete(msg.of);
      if (set.parts.length !== msg.seq + 1 || Array.from(set.parts).includes(undefined)) {
        throw new Error(`chunked message ${msg.of} is missing parts`);
      }
      return JSON.parse(new TextDecoder().decode(fromB64(set.parts.join(""))));
    }
  }

  return { MAX, frame, Joiner };
})();

if (typeof module === "object") module.exports = Wire; // for the node test in tests/test_extension.py
