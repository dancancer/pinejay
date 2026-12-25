import { describe, expect, it } from "vitest";
import { isLanHost, isLoopbackHost, shareFullUrl } from "./share";

describe("isLoopbackHost / isLanHost", () => {
  it("distinguishes loopback hosts from LAN hosts", () => {
    for (const h of ["localhost", "127.0.0.1", "127.0.1.1", "[::1]", "::1", "0.0.0.0", "app.localhost"]) {
      expect(isLoopbackHost(h), h).toBe(true);
      expect(isLanHost(h), h).toBe(false);
    }
  });

  it("recognizes private IPv4/IPv6 and local domain names as LAN hosts", () => {
    for (const h of ["192.168.1.50", "10.0.0.8", "172.16.0.1", "172.31.255.254", "100.64.1.2", "fe80::1", "fd12::1", "mynas", "nas.local", "photo.lan", "box.home.arpa"]) {
      expect(isLoopbackHost(h), h).toBe(false);
      expect(isLanHost(h), h).toBe(true);
    }
  });

  it("does not flag public domains or public IP addresses", () => {
    for (const h of ["photos.example.com", "8.8.8.8", "172.32.0.1", "172.15.0.1", "192.169.1.1", "2001:db8::1"]) {
      expect(isLoopbackHost(h), h).toBe(false);
      expect(isLanHost(h), h).toBe(false);
    }
  });

  it("joins origin and share path cleanly", () => {
    expect(shareFullUrl("/s/abc", "http://192.168.1.9:8080")).toBe("http://192.168.1.9:8080/s/abc");
  });
});
