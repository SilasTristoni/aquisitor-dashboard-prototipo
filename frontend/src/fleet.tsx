import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider } from "./auth";
import Fleet from "./pages/Fleet";
import "./styles.css";
import "./fleet.css";

createRoot(document.getElementById("root")!).render(
  <BrowserRouter>
    <AuthProvider>
      <Fleet />
    </AuthProvider>
  </BrowserRouter>,
);
