// 딱알림 기록 수신함 (Cloudflare Worker + KV)
// 휴대폰 앱 → POST /op  : 매수·매도·수정 기록 1건 저장 (120일 보관)
// 서버(GitHub)  → GET  /ops : 저장된 기록 전부 받기
// 필요한 설정: KV 이름공간을 변수 이름 BOX 로 연결

const ALLOW = ['https://jwkmlove0504-sketch.github.io', 'http://localhost:8765'];
const KEEP_SEC = 60 * 60 * 24 * 120;

function cors(req) {
  const o = req.headers.get('Origin') || '';
  return {
    'Access-Control-Allow-Origin': ALLOW.includes(o) ? o : ALLOW[0],
    'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Content-Type': 'application/json; charset=utf-8',
  };
}
const out = (req, obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: cors(req) });

export default {
  async fetch(req, env) {
    if (req.method === 'OPTIONS') return new Response(null, { headers: cors(req) });
    const url = new URL(req.url);

    if (url.pathname === '/op' && req.method === 'POST') {
      const o = req.headers.get('Origin');
      if (o && !ALLOW.includes(o)) return out(req, { ok: false, err: 'origin' }, 403);
      const txt = await req.text();
      if (txt.length > 4000) return out(req, { ok: false, err: 'too big' }, 413);
      let op;
      try { op = JSON.parse(txt); } catch (e) { return out(req, { ok: false, err: 'bad json' }, 400); }
      if (!op || typeof op.act !== 'string') return out(req, { ok: false, err: 'no act' }, 400);
      const id = String(op.id || Math.random().toString(36).slice(2)).slice(0, 40);
      const key = 'op:' + String(Date.now()).padStart(14, '0') + ':' + id;
      // 짧은 기록은 metadata(최대 1KB)에도 넣어 두면 목록 조회 한 번으로 전부 읽을 수 있음
      const small = new TextEncoder().encode(txt).length < 900;
      await env.BOX.put(key, txt, small ? { expirationTtl: KEEP_SEC, metadata: { m: txt } } : { expirationTtl: KEEP_SEC });
      return out(req, { ok: true, key });
    }

    if (url.pathname === '/ops' && req.method === 'GET') {
      const ops = [];
      let cursor;
      do {
        const r = await env.BOX.list({ prefix: 'op:', cursor });
        for (const k of r.keys) {
          let m = k.metadata && k.metadata.m;
          if (!m) m = await env.BOX.get(k.name);
          if (m) ops.push({ k: k.name, m });
        }
        cursor = r.list_complete ? null : r.cursor;
      } while (cursor);
      return out(req, { ok: true, n: ops.length, ops });
    }

    return out(req, { ok: true, app: '딱알림 수신함' });
  },
};
