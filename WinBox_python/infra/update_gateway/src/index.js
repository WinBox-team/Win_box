// Public read-only gateway. Uploads are possible only through the authenticated publisher.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!["GET", "HEAD"].includes(request.method))
      return new Response("Method not allowed", {status: 405, headers: {Allow: "GET, HEAD"}});
    if (url.pathname === "/manifest") {
      const code=request.headers.get("X-WinBox-Test-Code") || "";
      if (code) {
        if (!/^[A-Za-z0-9_-]{6,96}$/.test(code)) return new Response("Invalid testing code",{status:403,headers:{"Cache-Control":"no-store"}});
        const digest=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(code));
        const hex=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,"0")).join("");
        if (code.length>96 || !env.TEST_CODE_SHA256 || hex!==env.TEST_CODE_SHA256)
          return new Response("Invalid testing code",{status:403,headers:{"Cache-Control":"no-store"}});
      }
      let object=await env.UPDATES.get(code ? "channel/manifest.json" : "channel/stable.json");
      if (!object && !code) object=await env.UPDATES.get("channel/manifest.json");
      const headers={"Cache-Control":"no-store","Vary":"X-WinBox-Test-Code","X-Content-Type-Options":"nosniff"};
      if (!object) return new Response(null,{status:204,headers});
      if (object.size>65536) return new Response("Invalid manifest",{status:503,headers});
      const text=await object.text();
      let version;
      try {version=JSON.parse(text).payload.version;}catch {return new Response("Invalid manifest",{status:503,headers});}
      if (!code && !/^\d+(?:\.\d+){1,3}$/.test(version)) return new Response(null,{status:204,headers});
      headers["Content-Type"]="application/json; charset=utf-8";
      return new Response(request.method==="HEAD" ? null : text,{status:200,headers});
    }
    let key;
    if (/^\/files\/[a-f0-9]{64}\/WinBox_v[0-9A-Za-z._-]+\.zip$/.test(url.pathname))
      key = url.pathname.slice(1);
    else if (/^\/(blobs\/[a-f0-9]{64}\.z|catalog\/[a-f0-9]{64}\.json)$/.test(url.pathname))
      key = url.pathname.slice(1);
    else return new Response("Not found", {status: 404});
    const isFile = key.startsWith("files/");
    const isBlob = key.startsWith("blobs/");
    // WinBox 自身更新按内容寻址下载 blobs；整包 files 和更新分块都必须支持续传。
    const ranged = (isFile || isBlob) && request.method === "GET" && request.headers.has("Range");
    const options = ranged ? {range: request.headers} : {};
    const object = request.method === "HEAD"
      ? await env.UPDATES.head(key) : await env.UPDATES.get(key, options);
    if (!object) return new Response("Not found", {status: 404});
    const headers = new Headers();
    object.writeHttpMetadata(headers);
    headers.set("ETag", object.httpEtag);
    headers.set("X-Content-Type-Options", "nosniff");
    headers.set("Cache-Control", key !== "channel/manifest.json"
      ? "public, max-age=31536000, immutable" : "public, max-age=300");
    headers.set("Content-Type", isFile ? "application/zip" : key.startsWith("blobs/") ? "application/octet-stream" : "application/json; charset=utf-8");
    headers.set("Content-Length", String(ranged && object.range ? object.range.length : object.size));
    if (isFile || isBlob) {
      headers.set("Accept-Ranges", "bytes");
    }
    if (isFile) {
      headers.set("Content-Disposition", 'attachment; filename="' + key.split("/").pop() + '"');
    }
    let status = 200;
    if (ranged && object.range) {
      const {offset, length} = object.range;
      headers.set("Content-Range", "bytes " + offset + "-" + (offset + length - 1) + "/" + object.size);
      status = 206;
    }
    return new Response(request.method === "HEAD" ? null : object.body, {status, headers});
  }
};
