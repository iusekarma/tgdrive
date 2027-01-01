import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import type { FaceOrder } from "../api";
import { FACE_ORDERS, FacesSkeleton, useFaceOrder, useFoundFaces } from "../components/foundFaces";
import { Bar, Tabs, useFolderWay } from "../components/galleryBars";
import { useUndo } from "../components/maybeFaces";
import { PageHeader } from "../components/pageBars";
import { useFaces, usePeople } from "../components/people";
import { Dock, Main, Notice, Page } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { order, ViewControls } from "../components/viewControls";
import { peopleUrl, personFacesUrl, personUrl } from "../format";

/** Every face of one person, for sure or maybe, to take out those that aren't theirs. Under a
 * folder (:folderId), only those in it, at any depth. */
export default function PersonFacesPage() {
  const { drive = "", personId = "", folderId: folder = null } = useParams();
  useFaces(drive);   // refreshes them once files were looked at, or faces grouped
  const way = useFolderWay(drive, folder);
  const people = usePeople(drive);
  const person = people.data?.people.find((p) => p.id === personId);
  const [sort, setSort] = useFaceOrder();
  const [notice, setNotice] = useState<string | null>(null);
  const undo = useUndo();
  const faces = useFoundFaces({
    drive, folder, person, order: sort, enabled: person !== undefined,
    onNotice: (text, back) => (text && back ? (setNotice(null), undo.said(text, back)) : setNotice(text)),
  });
  const name = person ? (person.name ?? "No name yet") : "Person";
  return (
    <>
      <Page>
        <Bar drive={drive} steps={[...way.steps, { name: "People", to: peopleUrl(drive, folder) }, { name, to: personUrl(drive, personId, folder) }, { name: "Faces" }]} />
        <Main>
          <PageHeader
            title={name}
            actions={
              <>
                {faces.total > 0 && (
                  <Button size="sm" disabled={faces.gathering} title="Every face here (Ctrl+A)" onClick={() => void faces.selectAll()}>
                    Select all
                  </Button>
                )}
              </>
            }
          >
            <span className="truncate">
              {person ? faces.text : people.isPending && "Loading…"}
              {folder && ` in ${way.name}`}
            </span>
            {folder && (
              <Link to={personFacesUrl(drive, personId)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                Show all
              </Link>
            )}
          </PageHeader>
          <Tabs drive={drive} folder={folder} person={personId} here="faces">
            <ViewControls controls={[faces.total > 1 && order({ value: sort, options: Object.entries(FACE_ORDERS) as [FaceOrder, string][], onChange: setSort })]} />
          </Tabs>
          <ErrorNote>{way.error?.message ?? people.error?.message ?? (people.isSuccess && !person ? "This person is no longer here. Their faces may be with someone else now." : null)}</ErrorNote>
          {people.isPending && <FacesSkeleton />}
          {faces.list}
        </Main>
        <Dock>
          {notice && (
            <Notice onDismiss={() => setNotice(null)}>{notice}</Notice>
          )}
          {undo.toast}
          {faces.bar}
        </Dock>
      </Page>
      {faces.over}
    </>
  );
}
