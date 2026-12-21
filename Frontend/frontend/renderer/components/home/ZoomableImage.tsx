import { useCallback, useRef, useState } from "react";
import { useLang } from "../../lib/i18n";
import { ImageLightbox } from "./ChatFileImage";

export const ZoomableImage = ({ src, name, alt = "" }: { src: string; name: string; alt?: string }) => {
  const { t } = useLang();
  const opener = useRef<HTMLButtonElement>(null);
  const [openSrc, setOpenSrc] = useState<string | null>(null);
  const close = useCallback(() => {
    setOpenSrc(null);
    opener.current?.focus();
  }, []);

  return (
    <>
      <button ref={opener} className="chat-zoom-image" type="button"
        aria-label={t("chat.image.enlarge", { name })} onClick={() => setOpenSrc(src)}>
        <img src={src} alt={alt} />
      </button>
      {openSrc === src && <ImageLightbox url={src} label={name} onClose={close} />}
    </>
  );
};
