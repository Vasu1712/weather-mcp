"""One-command end-to-end runner for the India Weather & MCP Data Platform (100% offline).

Usage:
    python3 src/run_all.py
"""

from demos import run_all_demos
from mcp_forecasting import run_mcp_forecasting
from pipeline import run_pipeline
from weather_agent import run_agent_examples


def main():
    print("=" * 72)
    print("INDIA WEATHER & IEX MCP DATA PLATFORM — FULL OFFLINE RUN")
    print("=" * 72)
    run_pipeline(reset=True)
    run_all_demos()
    run_mcp_forecasting()
    run_agent_examples()
    print("\n" + "=" * 72)
    print("END-TO-END RUN COMPLETED SUCCESSFULLY.")
    print("=" * 72)


if __name__ == "__main__":
    main()
