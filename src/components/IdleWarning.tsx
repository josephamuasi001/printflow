interface Props {
  secondsLeft: number;
  onStay: () => void;
}

/** Shown during the last minute before the inactivity lock. */
export function IdleWarning({ secondsLeft, onStay }: Props) {
  return (
    <div className="idle-warning" role="alertdialog" aria-live="assertive" aria-labelledby="idle-warning-text">
      <p id="idle-warning-text">
        No activity for a while. PrintFlow will lock in <strong>{secondsLeft}</strong> second
        {secondsLeft === 1 ? "" : "s"}.
      </p>
      <button type="button" className="button" onClick={onStay}>
        Stay signed in
      </button>
    </div>
  );
}
