import atexit
import logging
import os
import signal
import subprocess
import time
from pathlib import Path
import requests

logger = logging.getLogger(__name__)


class ScraperService:
    """
    Manages the lifecycle of the local Amazon stealth scraper microservice (Node.js/Playwright).
    Automatically starts the server on port 4000 when the software starts, keeps it warm
    for consecutive sessions, and shuts it down cleanly when the software exits.
    """

    def __init__(self, port: int = 4000, project_root: Path | None = None):
        self.port = port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.health_url = f"{self.base_url}/health"

        if project_root is None:
            self.project_root = Path(__file__).resolve().parent.parent
        else:
            self.project_root = Path(project_root).resolve()

        self.scraper_dir = self.project_root / "customamazonscraper"
        self.server_js = self.scraper_dir / "server.js"
        self.logs_dir = self.project_root / "logs"
        self.log_file_path = self.logs_dir / "scraper.log"

        self.process: subprocess.Popen | None = None
        self._started_by_us = False
        self._log_file = None

        # Register cleanup on normal or unexpected Python exit
        atexit.register(self.stop)

    def is_running(self, timeout: float = 2.0) -> bool:
        """Check if scraper microservice is currently responding on port 4000."""
        try:
            resp = requests.get(self.health_url, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("status") == "ok"
            return False
        except Exception:
            return False

    def is_browser_ready(self, timeout: float = 2.0) -> bool:
        """Check if stealth browser pool is initialized."""
        try:
            resp = requests.get(self.health_url, timeout=timeout)
            if resp.status_code == 200:
                return bool(resp.json().get("browserReady"))
            return False
        except Exception:
            return False

    def start(self, max_wait: int = 30) -> bool:
        """
        Start the scraper microservice if it is not already running.
        Waits until the server is responsive and browser pool is ready.
        """
        if self.is_running():
            print(f"[Scraper] Amazon Scraper microservice is already active on {self.base_url}")
            return True

        if not self.server_js.exists():
            print(f"[Scraper] Error: {self.server_js} not found!")
            return False

        print(f"[Scraper] Launching Amazon Scraper microservice on {self.base_url}...")
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._log_file = open(self.log_file_path, "a", encoding="utf-8")

        try:
            self.process = subprocess.Popen(
                ["node", "server.js"],
                cwd=str(self.scraper_dir),
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                preexec_fn=os.setsid,  # Create process group for clean kill
            )
            self._started_by_us = True
        except Exception as e:
            print(f"[Scraper] Failed to launch Node process: {e}")
            if self._log_file:
                self._log_file.close()
                self._log_file = None
            return False

        # Wait for service to become responsive
        start_time = time.time()
        print("[Scraper] Warming up stealth browser pool", end="", flush=True)
        ready = False
        while time.time() - start_time < max_wait:
            if self.is_running(timeout=1.0):
                if self.is_browser_ready(timeout=1.0):
                    ready = True
                    break
            print(".", end="", flush=True)
            time.sleep(1.0)

        if ready:
            print(f" Ready! (PID: {self.process.pid})")
            return True
        elif self.is_running():
            print(f" Service up, warming browser in background. (PID: {self.process.pid})")
            return True
        else:
            print(f"\n[Scraper] Warning: Scraper did not report ready within {max_wait}s. Check {self.log_file_path}")
            return False

    def stop(self) -> None:
        """Gracefully stop the scraper microservice if it was started by this instance."""
        if not self._started_by_us or not self.process:
            return

        print("\n[Scraper] Shutting down Amazon Scraper microservice...")
        try:
            # Send SIGINT to the process group
            os.killpg(os.getpgid(self.process.pid), signal.SIGINT)
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            print("[Scraper] Forcing termination of scraper process group...")
            try:
                os.killpg(os.getpgid(self.process.pid), signal.SIGKILL)
            except Exception:
                pass
        except Exception as e:
            logger.debug(f"Error stopping scraper process: {e}")

        self.process = None
        self._started_by_us = False

        if self._log_file and not self._log_file.closed:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

        print("[Scraper] Microservice stopped cleanly.")


# Export global singleton
scraper_service = ScraperService()
