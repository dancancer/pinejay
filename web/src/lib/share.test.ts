import { describe, expect, it } from "vitest";
import { isLanHost, shareFullUrl } from "./share";

describe("isLanHost", () => {
  it("recognizes localhost, private IPv4/IPv6, and local domain names", () => {
    for (const h of ["localhost", "127.0.0.1", "[::1]", "192.168.1.50", "10.0.0.8", "172.16.0.1", "172.31.255.254", "100.64.1.2", "fe80::1", "fd12::1", "mynas", "nas.local", "photo.lan", "box.home.arpa"]) {
      expect(isLanHost(h), h).toBe(true);
    }
  });

  it("does not flag public domains or public IP addresses", () => {
    for (const h of ["photos.example.com", "8.8.8.8", "172.32.0.1", "172.15.0.1", "192.169.1.1", "2001:db8::1"]) {
      expect(isLanHost(h), h).toBe(false);
    }
  });

  it("joins origin and share path cleanly", () => {
    expect(shareFullUrl("/s/abc", "http://192.168.1.9:8080")).toBe("http://192.168.1.9:8080/s/abc");
  });
});
