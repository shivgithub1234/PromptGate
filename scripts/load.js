// k6 run -e GATEWAY_KEY=... scripts/load.js
// Real traffic can incur BYOK provider charges on cache misses.
import http from 'k6/http';
import { check, sleep } from 'k6';
export const options = { vus: 5, duration: '30s' };
export default function () {
  const response = http.post(`${__ENV.GATEWAY_URL || 'http://localhost:8000'}/v1/chat/completions`, JSON.stringify({ model: 'auto', temperature: 0, max_tokens: 128, messages: [{ role: 'user', content: 'What is semantic caching?' }] }), { headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${__ENV.GATEWAY_KEY}` } });
  check(response, { 'completed or rate limited': r => [200, 429].includes(r.status) });
  sleep(1);
}
