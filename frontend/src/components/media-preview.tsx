"use client";

import { Download } from "lucide-react";
import { contentUrl, type Media } from "@/lib/api";
import { bytes, duration, resolution } from "@/lib/format";

/** Renders an output by its real content type: video, audio or still image. */
export function MediaPreview({ media, className = "" }: { media: Media; className?: string }) {
  const src = contentUrl(media.id);
  const kind = media.content_type.split("/")[0];
  return (
    <div className={className}>
      {kind === "video" && <video key={media.id} controls preload="metadata" className="aspect-video w-full bg-espresso" src={src} />}
      {kind === "audio" && <audio key={media.id} controls preload="metadata" className="w-full" src={src} />}
      {kind === "image" && (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={src} alt="Generated thumbnail" className="max-h-72 border border-line bg-surface" />
      )}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 font-mono text-[11.5px] text-muted">
        <span>
          {media.content_type} · {bytes(media.size_bytes)}
          {media.duration_s ? ` · ${duration(media.duration_s)}` : ""}
          {media.width ? ` · ${resolution(media.width, media.height)}` : ""}
        </span>
        <a href={contentUrl(media.id, true)} className="inline-flex items-center gap-1 font-sans text-[12.5px] font-medium text-terracotta hover:underline">
          <Download size={12} aria-hidden /> Download
        </a>
      </div>
    </div>
  );
}
