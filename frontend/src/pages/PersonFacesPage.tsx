import { X } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import type { FaceOrder } from "../api";
import { FACE_ORDERS, useFaceOrder, useFoundFaces } from "../components/foundFaces";
import { Bar, Tabs, useFolderWay } from "../components/galleryBars";
import { useUndo } from "../components/maybeFaces";
import { useFaces, usePeople } from "../components/people";
import { Dock, Page, Toast } from "../components/shell";
import { OrderMenu } from "../components/SortMenu";
import { Button, ErrorNote, ICON_BUTTON } from "../components/ui";
import { peopleUrl, personFacesUrl, personUrl } from "../format";

/** Every face of one person, for sure or maybe, to take out those that aren't theirs. Under a
 * folder (:folderId), only those in it, at any depth. */
export default function PersonFacesPage() {
  const { drive = "", personId = "", folderId: folder = null } = useParams();
  useFaces(drive);   // refreshes them once files were looked at, or faces grouped
  const way = useFolderWay(drive, folder);
  const people = usePeople(drive);
  const person = people.data?.people.find((p) => p.id === personId);
  const [order, setOrder] = useFaceOrder();
  const [notice, setNotice] = useState<string | null>(null);
  const undo = useUndo();
  const faces = useFoundFaces({
    drive, folder, person, order, enabled: person !== undefined,
    onNotice: (text, back) => (text && back ? (setNotice(null), undo.said(text, back)) : setNotice(text)),
  });
  const name = person ? (person.name ?? "No name yet") : "Person";
  return (
    <>
      <Page>
        <Bar drive={drive} steps={[...way.steps, { name: "People", to: peopleUrl(drive, folder) }, { name, to: personUrl(drive, personId, folder) }, { name: "Faces" }]} />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex flex-wrap items-end gap-x-2 gap-y-3">
            <div className="min-w-0 flex-1 basis-72">
              <h1 className="truncate text-2xl font-semibold tracking-tight">{name}</h1>
              <p className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
                <span className="truncate">
                  {person && faces.text}
                  {folder && ` in ${way.name}`}
                </span>
                {folder && (
                  <Link to={personFacesUrl(drive, personId)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                    Show all
                  </Link>
                )}
              </p>
            </div>
            {faces.total > 0 && (
              <Button size="sm" disabled={faces.gathering} title="Every face here (Ctrl+A)" onClick={() => void faces.selectAll()}>
                Select all
              </Button>
            )}
          </div>
          <Tabs drive={drive} folder={folder} person={personId} here="faces">
            {faces.total > 1 && <OrderMenu value={order} options={Object.entries(FACE_ORDERS) as [FaceOrder, string][]} onChange={setOrder} />}
          </Tabs>
          <ErrorNote>{way.error?.message ?? people.error?.message ?? (people.isSuccess && !person ? "This person is no longer here. Their faces may be with someone else now." : null)}</ErrorNote>
          {faces.list}
        </main>
        <Dock>
          {notice && (
            <Toast>
              <span className="min-w-0">{notice}</span>
              <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss" className={ICON_BUTTON}>
                <X size={16} />
              </button>
            </Toast>
          )}
          {undo.toast}
          {faces.bar}
        </Dock>
      </Page>
      {faces.over}
    </>
  );
}
