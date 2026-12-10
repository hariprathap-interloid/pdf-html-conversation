import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import Home from "./Home";
import Editor from "./Editor";
import "./styles.css";

// tiny hash router: #/  (projects)   #/p/<id>  (editor)
function useRoute(): string {
  const [hash, setHash] = useState(location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(location.hash || "#/");
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);
  return hash;
}

function App() {
  const route = useRoute();
  const m = route.match(/^#\/p\/([a-f0-9]{32})/);
  return m ? <Editor key={m[1]} id={m[1]} /> : <Home />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
