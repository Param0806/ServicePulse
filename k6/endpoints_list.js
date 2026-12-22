import http from 'k6/http';
import { check } from 'k6';

const base = __ENV.BASE_URL || 'http://localhost:8000';
const token = __ENV.TOKEN;
export const options = {
  vus: 50,
  duration: '2m',
  thresholds: { http_req_failed: ['rate<0.01'], http_req_duration: ['p(95)<500'] },
};

export default function () {
  const response = http.get(`${base}/api/v1/endpoints`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  check(response, { 'list returned 200': (r) => r.status === 200 });
}
