"use client";

import { useEffect } from "react";
import { PROVIDER_LABEL, type AppMedia, type MediaKind } from "@/lib/app-media";
import { CrossIcon } from "../agent-ui";

/**
 * Shows an app's demo video or presentation over the page. An upload is served
 * from /api/apps/<id>/<kind>: a video plays in the browser's player, a PDF in
 * its PDF viewer. A link shows in its provider's own viewer (YouTube, PowerPoint
 * for the web, Google Slides …).
 */
export default function AppMediaViewer({
  appId,
  appName,
  kind,
  media,
  onClose,
}: {
  appId: string;
  appName: string;
  kind: MediaKind;
  media: AppMedia;
  onClose: () => void;
}) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", esc);
      document.body.style.overflow = prev;
    };
  }, [onClose]);

  const src = media.kind === "file" ? `/api/apps/${encodeURIComponent(appId)}/${kind}` : media.embed;
  const title = `${appName}: ${kind === "video" ? "demo video" : "presentation"}`;
  const playable = kind === "video" && (media.kind === "file" || media.provider === "file");
  // A PDF shows in the browser's own viewer, which a sandboxed frame would block.
  const pdf = kind === "deck" && (media.kind === "file" || media.provider === "pdf");

  return (
    <div className="ap-video-back" onMouseDown={onClose}>
      <div className={`ap-video ${kind}`} role="dialog" aria-modal="true" aria-label={title} onMouseDown={(e) => e.stopPropagation()}>
        <div className="ap-video-head">
          <div className="grow">
            <div className="eyebrow">{kind === "video" ? "Demo video" : "Presentation"}</div>
            <h2>{appName}</h2>
          </div>
          {media.kind === "link" ? (
            <a className="ap-video-out" href={media.url} target="_blank" rel="noopener noreferrer">Open in {PROVIDER_LABEL[media.provider]} ↗</a>
          ) : kind === "deck" ? (
            <a className="ap-video-out" href={src} target="_blank" rel="noopener noreferrer">Open in a new tab ↗</a>
          ) : null}
          <button type="button" className="ap-close" onClick={onClose} aria-label="Close"><CrossIcon size={13} /></button>
        </div>
        <div className={`ap-video-stage ${kind}`}>
          {playable ? (
            // eslint-disable-next-line jsx-a11y/media-has-caption -- demo recordings come without captions
            <video src={src} controls autoPlay playsInline preload="metadata" />
          ) : pdf ? (
            <iframe src={src} title={title} />
          ) : (
            <iframe
              src={src}
              title={title}
              allow="autoplay; fullscreen; picture-in-picture; encrypted-media"
              allowFullScreen
              referrerPolicy="strict-origin-when-cross-origin"
              sandbox="allow-scripts allow-same-origin allow-presentation allow-popups allow-forms"
            />
          )}
        </div>
      </div>
    </div>
  );
}
