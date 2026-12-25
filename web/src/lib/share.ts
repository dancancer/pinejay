/** 判断分享链接的主机名是不是本机或局域网地址，用于复制链接时提醒对方需在同一网络。 */
export function isLanHost(rawHost: string): boolean {
  const host = rawHost.trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!host) return false;
  if (host === "localhost" || host === "localhost.localdomain" || host === "::1") return true;
  if (host.includes(":")) {
    // IPv6 本地链路（fe80::）或内网单播（fc00::/7）
    return /^(fe[89ab][0-9a-f]|f[cd][0-9a-f]{2}):/i.test(host);
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (m) {
    const [a, b] = [Number(m[1]), Number(m[2])];
    return a === 10 || a === 127 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127);
  }
  return !host.includes(".") || /\.(local|lan|home\.arpa|internal|home)$/.test(host);
}

export function shareFullUrl(path: string, origin = location.origin): string {
  return `${origin.replace(/\/$/, "")}${path.startsWith("/") ? path : `/${path}`}`;
}
