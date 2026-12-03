import { Navigate, Route, Routes } from "react-router-dom";

import Shell from "./components/shell";
import { UploadsProvider } from "./components/uploads";
import VaultGate from "./components/VaultGate";
import { PlayerProvider } from "./music/player";
import BrowserPage from "./pages/BrowserPage";
import DebugPage from "./pages/DebugPage";
import DrivesPage from "./pages/DrivesPage";
import MusicPage from "./pages/MusicPage";

export default function App() {
  return (
    <UploadsProvider>
      <VaultGate>
        {/* Inside the gate: locking tgdrive stops the music. */}
        <PlayerProvider>
          <Routes>
            <Route element={<Shell />}>
              <Route path="/" element={<DrivesPage />} />
              <Route path="/d/:drive" element={<BrowserPage />} />
              <Route path="/d/:drive/music/*" element={<MusicPage />} />
              <Route path="/d/:drive/debug/:nodeId" element={<DebugPage />} />
              <Route path="/d/:drive/:folderId" element={<BrowserPage />} />
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </PlayerProvider>
      </VaultGate>
    </UploadsProvider>
  );
}
