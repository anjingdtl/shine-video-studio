import { useEffect, useRef, useState } from 'react';

export type ImagePreviewProps = {
  thumbnail: string;
  original: string;
  label: string;
  buttonClassName?: string;
  imgClassName?: string;
};

/**
 * Shared clickable image thumbnail that opens a native full-resolution preview dialog.
 *
 * Used by both seven-stage and manual4 material cards so image inspection stays on
 * one consistent component and styling contract.
 */
export function ImagePreview({
  thumbnail,
  original,
  label,
  buttonClassName = 'media-preview-button',
  imgClassName,
}: ImagePreviewProps) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    setFailed(false);
  }, [thumbnail]);

  useEffect(() => {
    if (!open || !dialog.current) return;
    if (typeof dialog.current.showModal === 'function') {
      if (!dialog.current.open) dialog.current.showModal();
    } else {
      dialog.current.setAttribute('open', '');
    }
  }, [open]);

  const close = () => {
    if (dialog.current && typeof dialog.current.close === 'function' && dialog.current.open) {
      dialog.current.close();
    }
    setOpen(false);
  };

  return (
    <>
      <button
        type="button"
        className={buttonClassName}
        title={`点击放大预览：${label}`}
        aria-label={`放大查看 ${label}`}
        onClick={() => setOpen(true)}
      >
        {failed ? (
          <span className="media-preview-unavailable">预览不可用</span>
        ) : (
          <img
            src={thumbnail}
            alt={label}
            className={imgClassName}
            loading="lazy"
            decoding="async"
            onError={() => setFailed(true)}
          />
        )}
      </button>
      {open && (
        <dialog
          ref={dialog}
          className="media-preview-dialog"
          aria-label={`图片预览 ${label}`}
          onClose={() => setOpen(false)}
          onClick={(e) => {
            if (e.target === dialog.current) close();
          }}
        >
          <button type="button" onClick={close}>
            关闭预览
          </button>
          <img src={original} alt={label} />
          <p>{label}</p>
        </dialog>
      )}
    </>
  );
}
