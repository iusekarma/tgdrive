import { useState } from "react";

import type { Entry } from "../api";
import { Button, Dialog, DialogActions } from "./ui";

/** Before a run over many files, some of which it failed on before: whether to try those again. */
export function MakeDialog({ what, todo, failed, start, onClose }: {
  what: "thumbnail" | "video preview";
  todo: Entry[];
  failed: Entry[];
  start: (files: Entry[]) => void;
  onClose: () => void;
}) {
  const [again, setAgain] = useState(todo.length === 0);
  const count = todo.length + (again ? failed.length : 0);
  const files = (n: number) => `${n.toLocaleString()} ${what === "thumbnail" ? "file" : "video"}${n === 1 ? "" : "s"}`;
  return (
    <Dialog title={`Make ${what}s`} onClose={onClose}>
      <p className="text-sm text-muted">
        {todo.length > 0
          ? `${files(todo.length)} here ${todo.length === 1 ? "has" : "have"} no ${what} yet.`
          : `The only files here without a ${what} are ones it couldn't be made for.`}
      </p>
      <label className="mt-4 flex items-start gap-2.5 text-sm">
        <input type="checkbox" className="mt-0.5" checked={again} onChange={(e) => setAgain(e.target.checked)} />
        <span>
          <span className="font-medium">Include {files(failed.length)} that failed before</span>
          <span className="block text-muted">Each is read again, and will most likely fail again.</span>
        </span>
      </label>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button
          variant="primary"
          disabled={count === 0}
          onClick={() => {
            onClose();
            start(again ? [...todo, ...failed] : todo);
          }}
        >
          Make {count.toLocaleString()} {what}{count === 1 ? "" : "s"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
