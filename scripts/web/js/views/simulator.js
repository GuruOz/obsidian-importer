import { runEmailSimulator } from "../api.js";
import { renderMarkdown } from "../markdown.js";

let simAbortController = null;

export function initSimulatorView() {
  document.getElementById("sim-run").onclick = async () => {
    const simType = document.getElementById("sim-type").value;
    const content = document.getElementById("sim-input").value;
    if (!content.trim()) return;
    const statusEl = document.getElementById("sim-status");
    const cancelBtn = document.getElementById("sim-cancel");
    const runBtn = document.getElementById("sim-run");
    const proposedOut = document.getElementById("sim-output-proposed");
    const logsOut = document.getElementById("sim-output-logs");

    statusEl.textContent = "Simulating… This may take up to a minute.";
    proposedOut.innerHTML = "";
    logsOut.textContent = "";
    runBtn.style.display = "none";
    cancelBtn.style.display = "inline-flex";
    simAbortController = new AbortController();

    try {
      const res = await runEmailSimulator(
        { type: simType, content },
        simAbortController.signal,
      );
      if (res.ok) {
        const data = await res.json();
        proposedOut.innerHTML = data.proposed
          ? renderMarkdown(data.proposed)
          : "<i>No changes proposed.</i>";
        logsOut.textContent = (data.stderr || "") + "\n" + (data.stdout || "");
        statusEl.textContent = "Simulation complete (Exit code " + data.exit_code + ").";
      } else {
        statusEl.textContent = "Error running simulation.";
      }
    } catch (e) {
      statusEl.textContent = e.name === "AbortError" ? "Simulation cancelled." : "Error: " + e.message;
    } finally {
      runBtn.style.display = "inline-flex";
      cancelBtn.style.display = "none";
      simAbortController = null;
    }
  };

  document.getElementById("sim-cancel").onclick = () => {
    if (simAbortController) simAbortController.abort();
  };
}
