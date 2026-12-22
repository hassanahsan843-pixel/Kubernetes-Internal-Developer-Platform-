import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { ApiError } from "../lib/api";
import { App } from "./App";
import "./style.css";

const client = new QueryClient({
  defaultOptions: {
    queries: {
      refetchInterval: 30_000,
      retry: (count, error) => count < 2 && !(error instanceof ApiError && error.status in { 401: 1, 403: 1, 404: 1, 422: 1 }),
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
