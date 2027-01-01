import { Navigate, Route, Routes } from "react-router-dom";

import DriveGate from "./components/DriveGate";
import Shell from "./components/shell";
import { UploadsProvider } from "./components/uploads";
import VaultGate from "./components/VaultGate";
import VideoKeeper from "./components/VideoKeeper";
import { PlayerProvider } from "./music/player";
import BrowserPage from "./pages/BrowserPage";
import ActivityPage from "./pages/ActivityPage";
import DebugPage from "./pages/DebugPage";
import DriveDebugPage from "./pages/DriveDebugPage";
import DrivesPage from "./pages/DrivesPage";
import DuplicatesPage from "./pages/DuplicatesPage";
import FeedPage from "./pages/FeedPage";
import GalleryPage from "./pages/GalleryPage";
import PeoplePage from "./pages/PeoplePage";
import PersonFacesPage from "./pages/PersonFacesPage";
import MusicPage from "./pages/MusicPage";
import SettingsPage from "./pages/SettingsPage";
import TasksPage from "./pages/TasksPage";
import UploadsPage from "./pages/UploadsPage";
import TrashPage from "./pages/TrashPage";

export default function App() {
  return (
    <UploadsProvider>
      <VaultGate>
        {/* Inside the gate: locking tgdrive stops the music. */}
        <PlayerProvider>
          <Routes>
            <Route element={<Shell />}>
              <Route path="/" element={<DrivesPage />} />
              <Route path="/activity" element={<ActivityPage />} />
              <Route path="/uploads" element={<UploadsPage />} />
              <Route path="/tasks" element={<TasksPage />} />
              <Route element={<DriveGate />}>
                <Route path="/d/:drive" element={<BrowserPage />} />
                <Route path="/d/:drive/music/*" element={<MusicPage />} />
                <Route path="/d/:drive/debug" element={<DriveDebugPage />} />
                <Route path="/d/:drive/debug/:nodeId" element={<DebugPage />} />
                <Route path="/d/:drive/trash" element={<TrashPage />} />
                <Route path="/d/:drive/settings" element={<SettingsPage />} />
                <Route path="/d/:drive/duplicates" element={<DuplicatesPage />} />
                {/* Starred items stand in for a folder, as search results do. */}
                <Route path="/d/:drive/starred" element={<BrowserPage starred />} />
                <Route path="/d/:drive/photos" element={<GalleryPage key="photos" view="photos" />} />
                <Route path="/d/:drive/photos/feed" element={<FeedPage />} />
                <Route path="/d/:drive/photos/folders" element={<GalleryPage view="folders" />} />
                <Route path="/d/:drive/photos/folders/:folderId" element={<GalleryPage view="folder" />} />
                <Route path="/d/:drive/photos/folders/:folderId/folders" element={<GalleryPage view="folders" />} />
                <Route path="/d/:drive/photos/folders/:folderId/albums" element={<GalleryPage view="albums" />} />
                <Route path="/d/:drive/photos/folders/:folderId/albums/:albumId" element={<GalleryPage view="album" />} />
                <Route path="/d/:drive/photos/people" element={<PeoplePage />} />
                <Route path="/d/:drive/photos/folders/:folderId/people" element={<PeoplePage />} />
                <Route path="/d/:drive/photos/people/:personId" element={<GalleryPage view="person" />} />
                <Route path="/d/:drive/photos/people/:personId/faces" element={<PersonFacesPage />} />
                <Route path="/d/:drive/photos/folders/:folderId/people/:personId/faces" element={<PersonFacesPage />} />
                <Route path="/d/:drive/photos/people/:personId/folders" element={<GalleryPage view="personFolders" />} />
                <Route path="/d/:drive/photos/people/:personId/folders/:folderId" element={<GalleryPage view="personFolder" />} />
                <Route path="/d/:drive/photos/folders/:folderId/people/:personId" element={<GalleryPage view="person" />} />
                <Route path="/d/:drive/photos/folders/:folderId/people/:personId/folders" element={<GalleryPage view="personFolders" />} />
                <Route path="/d/:drive/photos/albums" element={<GalleryPage view="albums" />} />
                <Route path="/d/:drive/photos/albums/:albumId" element={<GalleryPage view="album" />} />
                <Route path="/d/:drive/:folderId" element={<BrowserPage />} />
              </Route>
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          <VideoKeeper />
        </PlayerProvider>
      </VaultGate>
    </UploadsProvider>
  );
}
