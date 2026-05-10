import {
  forwardRef,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from "react";
import styles from "./chat.module.css";

export interface InputBarProps {
  onSend: (text: string) => void;
  onImage: (file: File) => void;
  disabled?: boolean;
  placeholder?: string;
}

const MAX_BYTES = 5 * 1024 * 1024;
const ALLOWED = ["image/jpeg", "image/jpg", "image/png", "application/pdf"];
const ALLOWED_EXT = /\.(jpe?g|png|pdf)$/i;

function isAllowed(file: File): boolean {
  if (file.size > MAX_BYTES) return false;
  if (file.type && ALLOWED.includes(file.type.toLowerCase())) return true;
  return ALLOWED_EXT.test(file.name);
}

function fileToThumb(file: File): Promise<string | undefined> {
  if (!file.type.startsWith("image/")) return Promise.resolve(undefined);
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : undefined);
    reader.onerror = () => resolve(undefined);
    reader.readAsDataURL(file);
  });
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

const InputBar = forwardRef<HTMLInputElement, InputBarProps>(function InputBar(
  { onSend, onImage, disabled = false, placeholder = "Type a message…" },
  ref,
) {
  const [text, setText] = useState("");
  const [pendingFile, setPendingFile] = useState<File | undefined>(undefined);
  const [pendingThumb, setPendingThumb] = useState<string | undefined>(undefined);
  const [fileError, setFileError] = useState<string | undefined>(undefined);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!pendingFile) {
      setPendingThumb(undefined);
      return;
    }
    let cancelled = false;
    fileToThumb(pendingFile).then((thumb) => {
      if (!cancelled) setPendingThumb(thumb);
    });
    return () => {
      cancelled = true;
    };
  }, [pendingFile]);

  const submit = () => {
    if (disabled) return;
    if (pendingFile) {
      onImage(pendingFile);
      setPendingFile(undefined);
      setPendingThumb(undefined);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
    const value = text.trim();
    if (value) {
      onSend(value);
      setText("");
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  };

  const onFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!isAllowed(file)) {
      setFileError("Please pick a .jpg, .png, or .pdf under 5 MB.");
      e.target.value = "";
      return;
    }
    setFileError(undefined);
    setPendingFile(file);
  };

  const clearFile = () => {
    setPendingFile(undefined);
    setPendingThumb(undefined);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const canSend = !disabled && (text.trim().length > 0 || Boolean(pendingFile));

  return (
    <div className={styles.inputBar}>
      {pendingFile && (
        <div
          className={styles.preview}
          role="status"
          aria-live="polite"
          data-testid="image-preview"
        >
          {pendingThumb ? (
            <img className={styles.previewThumb} src={pendingThumb} alt="Preview" />
          ) : (
            <span className={styles.previewThumb} aria-hidden="true" />
          )}
          <span className={styles.previewMeta}>
            <span className={styles.previewName}>{pendingFile.name}</span>
            <span className={styles.previewSize}>{formatBytes(pendingFile.size)}</span>
          </span>
          <button
            type="button"
            className={styles.previewClear}
            onClick={clearFile}
            aria-label="Remove attached file"
          >
            ✕
          </button>
        </div>
      )}
      {fileError && (
        <div role="alert" className={styles.errorBanner}>
          <span>{fileError}</span>
          <button
            type="button"
            className={styles.errorBannerClose}
            onClick={() => setFileError(undefined)}
            aria-label="Dismiss error"
          >
            ✕
          </button>
        </div>
      )}
      <div className={styles.inputRow}>
        <button
          type="button"
          className={styles.iconButton}
          onClick={() => fileInputRef.current?.click()}
          disabled={disabled}
          aria-label="Attach a picture or PDF"
          title="Attach a picture or PDF"
        >
          📎
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept=".jpg,.jpeg,.png,.pdf,image/jpeg,image/png,application/pdf"
          onChange={onFile}
          style={{ display: "none" }}
          data-testid="file-input"
        />
        <input
          ref={ref}
          className={styles.input}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          disabled={disabled}
          placeholder={placeholder}
          aria-label="Message Buddy"
          inputMode="text"
          autoComplete="off"
          data-testid="chat-input"
        />
        <button
          type="button"
          className={styles.sendButton}
          onClick={submit}
          disabled={!canSend}
          aria-label="Send message"
          data-testid="chat-send"
        >
          Send
        </button>
      </div>
    </div>
  );
});

export default InputBar;
