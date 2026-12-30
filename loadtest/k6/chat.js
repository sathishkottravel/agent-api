// Basic k6 load test for agent-api, run against the keyless echo model.
//   k6 run -e BASE_URL=http://localhost:8080 -e API_KEY=dev -e PROFILE=smoke loadtest/k6/chat.js
// The target needs ENABLE_ECHO_MODEL=true and CHAT_RATE_LIMIT_PER_MINUTE=0.
import http from 'k6/http';
import { check, fail } from 'k6';

const BASE_URL = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
const API_KEY = __ENV.API_KEY || '';
const PROFILE = __ENV.PROFILE || 'smoke';
const SOURCE_URL = __ENV.SOURCE_URL || 'https://example.com';

const profiles = {
  smoke: { vus: 1, duration: '30s' },
  load: {
    stages: [
      { duration: '30s', target: 20 },
      { duration: '1m', target: 20 },
      { duration: '15s', target: 0 },
    ],
  },
};
if (!profiles[PROFILE]) {
  throw new Error(`unknown PROFILE "${PROFILE}", expected smoke or load`);
}

export const options = {
  ...profiles[PROFILE],
  thresholds: {
    'http_req_failed{expected_response:true}': ['rate<0.01'],
    checks: ['rate>0.99'],
    'http_req_duration{name:chat}': ['p(95)<2000'],
  },
};

const json = { 'Content-Type': 'application/json' };
const authed = { ...json, 'X-API-Key': API_KEY };

export function setup() {
  // /health, not /healthz: Cloud Run's *.run.app front end reserves paths ending in "z".
  const health = http.get(`${BASE_URL}/health`);
  if (health.status !== 200) fail(`health check failed: ${health.status}`);

  const ingest = http.post(
    `${BASE_URL}/sources`,
    JSON.stringify({ protocolVersion: 1, kind: 'url', url: SOURCE_URL }),
    { headers: authed },
  );
  if (ingest.status !== 202 || ingest.json('status') !== 'ready') {
    fail(`ingestion failed: ${ingest.status} ${ingest.body}`);
  }
  return { sourceId: ingest.json('sourceId') };
}

export default function (data) {
  const body = JSON.stringify({
    protocolVersion: 1,
    conversationId: `k6-${__VU}`,
    question: `What is this page about? (iteration ${__ITER})`,
    sourceIds: [data.sourceId],
    history: [],
    attempt: 1,
    model: 'echo:default',
  });

  const res = http.post(`${BASE_URL}/chat`, body, {
    headers: { ...authed, Accept: 'text/event-stream' },
    tags: { name: 'chat' },
  });
  check(res, {
    'chat status is 200': (r) => r.status === 200,
    'chat streams text-delta': (r) => r.body.includes('"type":"text-delta"'),
    'chat ends with done': (r) => /data: \{"type":"done"[^\n]*\n\n$/.test(r.body),
  });

  const anon = http.post(`${BASE_URL}/chat`, body, {
    headers: json,
    tags: { name: 'chat-no-key' },
    responseCallback: http.expectedStatuses(401),
  });
  check(anon, { 'no key is 401': (r) => r.status === 401 });
}
