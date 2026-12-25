import sys
sys.dont_write_bytecode = True
import json
import urllib.parse
import urllib.request
from datetime import date, timedelta
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("ccc")

@mcp.tool()
def search_talks(query: str) -> list[dict]:
    """Search media.ccc.de for tech videos"""
    url = "https://media.ccc.de/public/events/search?q=" + urllib.parse.quote(query)

    try:
        with urllib.request.urlopen(url) as r:
            events = json.load(r).get("events", [])
    except Exception as e:
        return [{"error": f"Fehler bei der CCC-API-Abfrage: {str(e)}"}]

    cutoff = (date.today() - timedelta(days=4 * 365)).isoformat()

    results = [
        {
            "title": e.get("title", "Unbekannter Titel"),
            "description": (e.get("description") or "")[:500],
            "url": e.get("frontend_link", "")
        }
        for e in events
        if (e.get("release_date") or "")[:10] > cutoff
    ]

    return results[:10]

if __name__ == "__main__":
    mcp.run()
