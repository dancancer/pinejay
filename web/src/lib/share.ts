/** 判断主机名是不是只在这台电脑上有效的回环地址（别人一定打不开）。 */
export function isLoopbackHost(rawHost: string): boolean {
  const host = rawHost.trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return false;
  if (host === "localhost" || host === "localhost.localdomain" || host.endsWith(".localhost") || host === "::1" || host === "::" || host === "0.0.0.0") return true;
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  return Boolean(m && Number(m[1]) === 127);
}

/** 判断分享链接的主机名是不是局域网地址（排除仅本机可见的回环地址），用于复制链接时提醒对方需在同一网络。 */
export function isLanHost(rawHost: string): boolean {
  const host = rawHost.trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!host || isLoopbackHost(host)) return false;
  if (host.includes(":")) {
    // IPv6 本地链路（fe80::）或内网单播（fc00::/7）
    return /^(fe[89ab][0-9a-f]|f[cd][0-9a-f]{2}):/i.test(host);
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (m) {
    const [a, b] = [Number(m[1]), Number(m[2])];
    return a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127);
  }
  return !host.includes(".") || /\.(local|lan|home\.arpa|internal|home)$/.test(host);
}

export function shareFullUrl(path: string, origin = location.origin): string {
  return `${origin.replace(/\/$/, "")}${path.startsWith("/") ? path : `/${path}`}`;
}
