// Phase 6: realistic traffic. Open-model arrivals (constant arrival rate, so a
// slow gateway cannot slow the offered load down) with Zipf-distributed prompt
// popularity: rank r is requested with probability proportional to 1 / r^s.
//
//   k6 run -e BASE=http://127.0.0.1:8088 -e PROMPTS=.local/paper/qqp_prompts.json \
//          -e S=1.0 -e RATE=4 -e DURATION=5m -e SEED=20261210 bench/paper/k6/zipf.js
import http from 'k6/http';
import { check } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { SharedArray } from 'k6/data';

const BASE = __ENV.BASE || 'http://127.0.0.1:8088';
const KEY = __ENV.KEY || 'sk-dev-acme';
const S = parseFloat(__ENV.S || '1.0');
const SEED = parseInt(__ENV.SEED || '20261210', 10);
const MAX_TOKENS = parseInt(__ENV.MAX_TOKENS || '256', 10);
const RUN_TAG = __ENV.RUN_TAG || `zipf-s${S}`;

const prompts = new SharedArray('prompts', () => JSON.parse(open(__ENV.PROMPTS)));

// Cumulative Zipf weights over the prompt pool, built once per VU.
const cdf = (() => {
  const w = prompts.map((_, i) => 1 / Math.pow(i + 1, S));
  const total = w.reduce((a, b) => a + b, 0);
  let acc = 0;
  return w.map((x) => (acc += x / total));
})();

// mulberry32: small, seedable PRNG so a run is reproducible per (seed, VU, iteration).
function mulberry32(a) {
  return function () {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function sampleRank(u) {
  let lo = 0, hi = cdf.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (cdf[mid] < u) lo = mid + 1; else hi = mid;
  }
  return lo;
}

export const options = {
  discardResponseBodies: true,
  scenarios: {
    zipf: {
      executor: 'constant-arrival-rate',
      rate: parseInt(__ENV.RATE || '4', 10),
      timeUnit: __ENV.TIME_UNIT || '1s',
      duration: __ENV.DURATION || '5m',
      preAllocatedVUs: parseInt(__ENV.VUS || '64', 10),
      maxVUs: parseInt(__ENV.MAX_VUS || '512', 10),
    },
  },
  summaryTrendStats: ['p(50)', 'p(95)', 'p(99)', 'avg', 'count'],
};

const hits = new Counter('cache_hit');
const misses = new Counter('cache_miss');
const other = new Counter('cache_other');
const upstream = new Counter('upstream_calls');
const ttftHit = new Trend('ttft_hit', true);
const ttftMiss = new Trend('ttft_miss', true);

export default function () {
  const rand = mulberry32(SEED ^ (__VU * 1000003) ^ (__ITER * 7919));
  const rank = sampleRank(rand());
  const body = JSON.stringify({
    model: 'local',
    stream: true,
    temperature: 0,
    max_tokens: MAX_TOKENS,
    messages: [
      { role: 'system', content: `You are concise. run: ${RUN_TAG}` },
      { role: 'user', content: prompts[rank] },
    ],
  });
  const res = http.post(`${BASE}/v1/chat/completions`, body, {
    headers: { authorization: `Bearer ${KEY}`, 'content-type': 'application/json' },
    timeout: '300s',
    tags: { rank_bucket: rank < 10 ? 'top10' : rank < 100 ? 'top100' : 'tail' },
  });
  check(res, { 'status 200': (r) => r.status === 200 });
  const cache = res.headers['X-Gateway-Cache'] || '';
  const ttft = res.timings.waiting; // time to first byte == first SSE frame
  if (cache === 'hit') { hits.add(1); ttftHit.add(ttft); }
  else if (cache === 'miss') { misses.add(1); ttftMiss.add(ttft); }
  else { other.add(1); }
  upstream.add(parseInt(res.headers['X-Gateway-Upstream-Calls'] || '0', 10));
}

export function handleSummary(data) {
  const out = __ENV.SUMMARY || 'k6_summary.json';
  return { [out]: JSON.stringify(data, null, 2) };
}
