// Production entry (npm start): Next.js behind a plain HTTP server so the client address
// comes from the socket. Client-sent address/token headers are always replaced.
import { randomBytes } from "node:crypto";
import { createServer } from "node:http";
import next from "next";
import { CLIENT_IP_HEADER, CLIENT_IP_TOKEN_ENV, CLIENT_IP_TOKEN_HEADER, clientIp } from "./app/lib/clientip.mjs";

// Fresh per process: route handlers forward the address only when this token is present.
const token = randomBytes(32).toString("hex");
process.env[CLIENT_IP_TOKEN_ENV] = token;

const port = Number(process.env.PORT || 3000);
const hostname = process.env.HOSTNAME_BIND || "0.0.0.0";
const app = next({ dev: false, hostname, port });
const handle = app.getRequestHandler();
await app.prepare();
createServer((req, res) => {
  const ip = clientIp(req.socket.remoteAddress, req.headers["x-forwarded-for"], process.env.WEB_TRUSTED_PROXIES);
  delete req.headers[CLIENT_IP_HEADER];
  delete req.headers[CLIENT_IP_TOKEN_HEADER];
  if (ip) {
    req.headers[CLIENT_IP_HEADER] = ip;
    req.headers[CLIENT_IP_TOKEN_HEADER] = token;
  }
  handle(req, res);
}).listen(port, hostname, () => console.log(`ONE web on http://${hostname}:${port}`));
