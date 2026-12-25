import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Outlet, useLocation, useNavigate, useParams } from "react-router-dom";

import { api } from "../api";

/** Around every page of a drive. Once the drive is locked (here, elsewhere, or by
 * a timeout), asks for its password, then comes back to the page. A locked
 * vault is handled above the router, by the login screen. */
export default function DriveGate() {
  const { drive = "" } = useParams();
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const drives = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  // Not by an old answer, while a new one is on its way: it may just have been unlocked.
  const locked = !drives.isFetching && drives.data?.find((d) => d.name === drive)?.unlocked === false;
  useEffect(() => {
    if (locked) navigate("/", { replace: true, state: { unlock: drive, from: pathname + search } });
  }, [locked, drive, pathname, search, navigate]);
  return locked ? null : <Outlet />;
}
