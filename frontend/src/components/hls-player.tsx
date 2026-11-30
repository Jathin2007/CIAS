"use client";

import { useEffect, useRef, useState } from "react";

/** Plays an HLS output: natively where supported (Safari), otherwise with hls.js (cookie sent). */
export function HlsPlayer({ src }: { src: string }) {
  const video = useRef<HTMLVideoElement>(null);
  const [info, setInfo] = useState<string>("");
  useEffect(() => {
    const v = video.current;
    if (!v) return;
    if (v.canPlayType("application/vnd.apple.mpegurl")) {
      v.src = src;
      setInfo("native HLS");
      return;
    }
    let hls: import("hls.js").default | null = null;
    let cancelled = false;
    import("hls.js").then(({ default: Hls }) => {
      if (cancelled || !Hls.isSupported()) {
        setInfo("HLS is not supported in this browser");
        return;
      }
      hls = new Hls({
        xhrSetup: (xhr) => {
          xhr.withCredentials = true;
        },
      });
      hls.loadSource(src);
      hls.attachMedia(v);
      hls.on(Hls.Events.MANIFEST_PARSED, (_e, d) => setInfo(`hls.js · ${d.levels.map((l) => `${l.height}p`).join(" / ")} · adaptive`));
      hls.on(Hls.Events.LEVEL_SWITCHED, (_e, d) => setInfo((s) => s.replace(/ · playing .*$/, "") + ` · playing ${hls?.levels[d.level]?.height}p`));
    });
    return () => {
      cancelled = true;
      hls?.destroy();
    };
  }, [src]);
  return (
    <div>
      <video ref={video} controls className="max-h-[360px] w-full bg-ink" />
      <p className="mt-1 font-mono text-[11px] text-muted">{info}</p>
    </div>
  );
}
