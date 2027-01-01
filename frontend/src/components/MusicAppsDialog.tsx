import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Plus, TriangleAlert } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { api, type MusicAccess, type MusicAccessList } from "../api";
import { formatDate, formatDateTime } from "../format";
import { checkNewPassword, CopyButton, CopyRow, NewPasswordFields } from "./driveDialogs";
import { DialogSkeleton } from "./states";
import { Button, Dialog, DialogActions, ErrorNote, Field, useSubmit } from "./ui";

type Screen =
  | { type: "list" }
  | { type: "new" }
  | { type: "show"; key: MusicAccess }
  | { type: "issued"; name: string; secret: string; isNew: boolean }
  | { type: "password" };

const when = (t: number) => formatDateTime(new Date(t * 1000));

/** When a sign-in was used, by what and from where: an app or address
 * you don't recognise points to a copied key. */
function LastUse({ a }: { a: MusicAccess }) {
  if (a.last_used_at === null) return <span>never used</span>;
  const by = [a.client && `by ${a.client}`, a.last_address && `from ${a.last_address}`].filter(Boolean).join(" ");
  return (
    <span>
      last used {when(a.last_used_at)}
      {by && ` ${by}`}
      {a.first_used_at !== null && a.first_used_at !== a.last_used_at && (
        <>
          {" · first "}
          {when(a.first_used_at)}
          {a.first_address && ` from ${a.first_address}`}
        </>
      )}
    </span>
  );
}

function Confirm({
  isProtected,
  value,
  onChange,
  autoFocus = false,
}: {
  isProtected: boolean;
  value: string;
  onChange: (v: string) => void;
  autoFocus?: boolean;
}) {
  return (
    <Field
      label={isProtected ? "Drive password" : "Master password"}
      type="password"
      autoComplete="current-password"
      autoFocus={autoFocus}
      required
      value={value}
      onChange={(e) => onChange(e.target.value)}
      hint="To confirm it's you."
    />
  );
}

function Secret({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-sm font-medium">{label}</p>
      <div className="mt-1.5 rounded-lg border border-brass/50 bg-brass/10 p-4">
        <p className="select-all break-all font-mono text-[15px] leading-relaxed">{value}</p>
      </div>
      <CopyButton text={value} label="Copy key" className="mt-3" />
    </div>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <p className="rounded-lg border border-brass/50 bg-brass/10 px-3 py-2 text-sm">{children}</p>;
}

/**
 * Sign-ins for music apps (Namida, Symfonium, Feishin...), which reach the
 * drive's music through the Subsonic API. API keys open the drive's music on
 * their own, even while tgdrive is locked, so making one, or showing one
 * again, is confirmed with a password; revoking one is not.
 */
export function MusicAppsDialog({
  drive,
  isProtected,
  onClose,
}: {
  drive: string;
  isProtected: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const queryKey = ["music-access", drive];
  const access = useQuery({ queryKey, queryFn: () => api.musicAccess(drive) });
  const [screen, setScreen] = useState<Screen>({ type: "list" });
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [revoking, setRevoking] = useState<string | null>(null);
  const { busy, error, setError, run } = useSubmit();

  const server = location.origin;
  // Legacy sign-in sends the key with every request; only HTTPS keeps it off the wire.
  const insecure = location.protocol === "http:" && !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);

  function go(next: Screen) {
    setPassword("");
    setNewPassword("");
    setRepeat("");
    setError(null);
    setScreen(next);
  }

  const update = (fn: (old: MusicAccessList) => MusicAccessList) =>
    queryClient.setQueryData<MusicAccessList>(queryKey, (old) => old && fn(old));

  function makeKey(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      const made = await api.createMusicKey(drive, name.trim(), password);
      update((old) => ({ ...old, keys: [...old.keys, made.key] }));
      setName("");
      go({ type: "issued", name: made.key.name ?? "", secret: made.secret, isNew: true });
    });
  }

  function showKey(key: MusicAccess) {
    return (e: FormEvent) => {
      e.preventDefault();
      void run(async () => {
        const { secret } = await api.showMusicKey(drive, key.id, password);
        go({ type: "issued", name: key.name ?? "", secret, isNew: false });
      });
    };
  }

  function savePassword(e: FormEvent) {
    e.preventDefault();
    const problem = checkNewPassword(newPassword, repeat);
    if (problem) {
      setError(problem);
      return;
    }
    void run(async () => {
      const made = await api.setMusicPassword(drive, password, newPassword);
      update((old) => ({ ...old, password: made }));
      go({ type: "list" });
    });
  }

  if (screen.type === "issued") {
    return (
      <Dialog title={`Key: ${screen.name}`} onClose={onClose}>
        <div className="space-y-4">
          <p className="text-sm text-muted">
            In the app, add a Subsonic (or OpenSubsonic) server with these details.
            {screen.isNew && " The key can be shown again here, after your password."}
          </p>
          <CopyRow label="Server address" value={server} />
          <Secret label="API key" value={screen.secret} />
          <div className="space-y-1.5 text-sm text-muted">
            <p>
              Apps that take an API key need nothing else. Apps that ask for a user name and password (Namida among them):
              user name <span className="font-medium text-ink">{drive}</span>, and the key as the password.
            </p>
            <p>
              In Namida, turn on legacy sign-in (and its option to encode the password): tgdrive doesn't support token
              sign-in.
            </p>
          </div>
        </div>
        <DialogActions>
          <Button variant="primary" onClick={() => go({ type: "list" })}>
            Done
          </Button>
        </DialogActions>
      </Dialog>
    );
  }

  if (screen.type === "new") {
    return (
      <Dialog title={`New key for ${drive}`} onClose={onClose}>
        <form onSubmit={makeKey} className="space-y-4">
          <Note>
            A key opens this drive's music on its own, without the master password, even while tgdrive is locked. Make
            one per device, and revoke it here if the device is lost.
          </Note>
          <Field
            label="Name"
            autoFocus
            required
            maxLength={100}
            placeholder="Namida on phone"
            value={name}
            onChange={(e) => setName(e.target.value)}
            hint="Which app, on which device."
          />
          <Confirm isProtected={isProtected} value={password} onChange={setPassword} />
          <ErrorNote>{error}</ErrorNote>
          <DialogActions>
            <Button onClick={() => go({ type: "list" })}>Cancel</Button>
            <Button variant="primary" type="submit" disabled={busy || !name.trim()}>
              {busy ? "Making…" : "Make key"}
            </Button>
          </DialogActions>
        </form>
      </Dialog>
    );
  }

  if (screen.type === "show") {
    return (
      <Dialog title={`Show key: ${screen.key.name}`} onClose={onClose}>
        <form onSubmit={showKey(screen.key)} className="space-y-4">
          <p className="text-sm text-muted">
            Enter your password again to see the key, for example to set an app up again after reinstalling it.
          </p>
          <Confirm isProtected={isProtected} value={password} onChange={setPassword} autoFocus />
          <ErrorNote>{error}</ErrorNote>
          <DialogActions>
            <Button onClick={() => go({ type: "list" })}>Cancel</Button>
            <Button variant="primary" type="submit" disabled={busy}>
              {busy ? "Checking…" : "Show key"}
            </Button>
          </DialogActions>
        </form>
      </Dialog>
    );
  }

  if (screen.type === "password") {
    const has = access.data?.password != null;
    return (
      <Dialog title={`${has ? "Change the" : "A"} password for music apps`} onClose={onClose}>
        <form onSubmit={savePassword} className="space-y-4">
          <p className="text-sm text-muted">
            For apps where typing a key is awkward. They sign in with the user name{" "}
            <span className="font-medium text-ink">{drive}</span> and this password. Like a key, it opens this drive's
            music on its own, so don't reuse your master or drive password.
          </p>
          <NewPasswordFields
            label="New password"
            password={newPassword}
            repeat={repeat}
            onPassword={setNewPassword}
            onRepeat={setRepeat}
            autoFocus
          />
          <Confirm isProtected={isProtected} value={password} onChange={setPassword} />
          <ErrorNote>{error}</ErrorNote>
          <DialogActions>
            <Button onClick={() => go({ type: "list" })}>Cancel</Button>
            <Button variant="primary" type="submit" disabled={busy}>
              {busy ? "Saving…" : "Save password"}
            </Button>
          </DialogActions>
        </form>
      </Dialog>
    );
  }

  const data = access.data;
  return (
    <Dialog title={`Music apps for ${drive}`} onClose={onClose}>
      {access.isPending && <DialogSkeleton />}
      {access.error && <ErrorNote>{access.error.message}</ErrorNote>}
      {data && (
        <div className="space-y-5">
          <p className="text-sm text-muted">
            Music apps that speak Subsonic (Namida, Symfonium, Feishin, DSub…) can play this drive's music library, and
            their plays, stars and playlists show here too.
          </p>
          {insecure && (
            <p className="flex gap-2 rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger">
              <TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              This page is on plain HTTP, so keys would cross the network readable by anyone on the way. Serve tgdrive
              over HTTPS before using them.
            </p>
          )}
          <CopyRow label="Server address" value={server} />

          <section>
            <h3 className="text-sm font-medium">API keys</h3>
            {data.keys.length === 0 ? (
              <p className="mt-1.5 text-sm text-muted">None yet. Make one for each app on each device.</p>
            ) : (
              <ul className="mt-2 divide-y divide-line rounded-lg border border-line">
                {data.keys.map((k) => (
                  <li key={k.id} className="px-3 py-2.5">
                    <div className="flex items-center gap-2">
                      <KeyRound size={15} className="shrink-0 text-muted" aria-hidden="true" />
                      <p className="min-w-0 flex-1 truncate text-sm font-medium">{k.name}</p>
                      {revoking === k.id ? (
                        <>
                          <Button size="sm" autoFocus onClick={() => setRevoking(null)}>
                            Keep
                          </Button>
                          <Button
                            size="sm"
                            variant="danger"
                            disabled={busy}
                            onClick={() =>
                              void run(async () => {
                                await api.revokeMusicKey(drive, k.id);
                                update((old) => ({ ...old, keys: old.keys.filter((x) => x.id !== k.id) }));
                                setRevoking(null);
                              })
                            }
                          >
                            Revoke
                          </Button>
                        </>
                      ) : (
                        <>
                          <Button size="sm" onClick={() => go({ type: "show", key: k })}>
                            Show
                          </Button>
                          <Button size="sm" onClick={() => setRevoking(k.id)}>
                            Revoke…
                          </Button>
                        </>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      Made {formatDate(k.created_at)} · <LastUse a={k} />
                    </p>
                  </li>
                ))}
              </ul>
            )}
            <Button className="mt-3" onClick={() => go({ type: "new" })}>
              <Plus size={16} />
              New key
            </Button>
          </section>

          <section>
            <h3 className="text-sm font-medium">Password</h3>
            {data.password ? (
              <>
                <p className="mt-1.5 text-sm text-muted">
                  User name <span className="font-medium text-ink">{drive}</span> · set {formatDate(data.password.created_at)}{" "}
                  · <LastUse a={data.password} />
                </p>
                <div className="mt-3 flex gap-2">
                  <Button onClick={() => go({ type: "password" })}>Change</Button>
                  <Button
                    variant="danger"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        await api.removeMusicPassword(drive);
                        update((old) => ({ ...old, password: null }));
                      })
                    }
                  >
                    Remove
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="mt-1.5 text-sm text-muted">
                  Optional, for apps where typing a key is awkward. A key is safer: each device gets its own.
                </p>
                <Button className="mt-3" onClick={() => go({ type: "password" })}>
                  Set a password
                </Button>
              </>
            )}
          </section>
          <ErrorNote>{error}</ErrorNote>
          <p className="text-xs text-muted">
            Token sign-in isn't supported: in apps that offer it (Namida does by default), turn on legacy sign-in.
          </p>
          <DialogActions>
            <Button onClick={onClose}>Close</Button>
          </DialogActions>
        </div>
      )}
    </Dialog>
  );
}
