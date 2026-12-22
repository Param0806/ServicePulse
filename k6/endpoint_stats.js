import http from 'k6/http';
import { check } from 'k6';

const base = __ENV.BASE_URL || 'http://localhost:8000';
const token = __ENV.TOKEN;
const endpointId = __ENV.ENDPOINT_ID;
export const options = {
  vus: 50,
  duration: '2m',
  thresholds: { http_req_failed: ['rate<0.01'], http_req_duration: ['p(95)<500'] },
};

export default function () {
  const response = http.get(`${base}/api/v1/endpoints/${endpointId}/stats`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  check(response, { 'stats returned 200': (r) => r.status === 200 });
}
