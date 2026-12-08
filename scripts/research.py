#!/usr/bin/env python3
"""
Research a gravel race using Claude with web search.
Outputs raw research dump following comprehensive methodology.
"""

import argparse
import os
import time
import anthropic
from pathlib import Path
from datetime import datetime


def load_research_prompt():
    """Load the research methodology prompt."""
    prompt_path = Path("skills/research_prompt.md")
    if prompt_path.exists():
        return prompt_path.read_text()
    else:
        # Fallback prompt if file doesn't exist
        return """
# Comprehensive Race Research Methodology

Research must be COMPREHENSIVE across multiple source types:

1. Official Sources: Race website, results, course data, social media
2. Forum Deep Dives: Reddit r/gravelcycling, TrainerRoad, Slowtwitch
3. YouTube: Race reports + READ THE COMMENTS (often more honest)
4. Strava/RideWithGPS: Segment data, ride reports, local insights
5. News & Media: VeloNews, CyclingTips, local papers
6. Podcasts: Race director interviews, pro rider reports

Extract:
- Specific mile markers where people suffer most
- Weather patterns across multiple years
- DNF rates and reasons
- Equipment failures (reveals terrain truth)
- Forum consensus on difficulty vs marketing
- Logistics that catch people off guard
- "The one thing everyone wishes they'd known"
"""


def get_search_queries(race_name: str) -> dict:
    """Generate comprehensive search queries for diverse sources."""
    from datetime import datetime
    
    current_year = datetime.now().year
    last_year = current_year - 1
    
    return {
        "official": [
            f"{race_name} official site",
            f"{race_name} rider guide pdf",
            f"{race_name} course map",
            f"{race_name} official website",
        ],
        "forums": [
            f"{race_name} site:reddit.com/r/gravelcycling",
            f"{race_name} site:reddit.com/r/cycling",
            f"{race_name} site:reddit.com/r/Velo",
            f"{race_name} site:trainerroad.com/forum",
            f"{race_name} site:forum.slowtwitch.com",
            f"{race_name} site:ridinggravel.com",
        ],
        "race_reports": [
            f"{race_name} race report blog",
            f"{race_name} race report site:rodeo-labs.com",
            f"{race_name} race report site:nofcksgivengravel.com",
            f"{race_name} race report site:sage.bike",
            f"{race_name} race recap {current_year}",
            f"{race_name} race recap {last_year}",
        ],
        "media": [
            f"{race_name} site:velonews.com",
            f"{race_name} site:cyclingtips.com",
            f"{race_name} site:cyclingweekly.com",
            f"{race_name} site:bikeradar.com",
            f"{race_name} site:escapecollective.com",
        ],
        "video": [
            f"{race_name} race report youtube",
            f"{race_name} {current_year} youtube",
            f"{race_name} POV gopro",
            f"{race_name} race video",
        ],
        "data": [
            f"{race_name} results {current_year}",
            f"{race_name} results {last_year}",
            f"{race_name} strava segment",
            f"{race_name} DNF rate",
            f"{race_name} finish times",
            f"{race_name} results athlinks",
            f"{race_name} results runsignup",
            f"{race_name} results bikereg",
        ],
        "weather": [
            f"{race_name} weather history",
            f"{race_name} heat {current_year}",
            f"{race_name} conditions {last_year}",
            f"{race_name} weather {last_year}",
        ],
        "gear": [
            f"{race_name} tire pressure",
            f"{race_name} tire recommendation",
            f"{race_name} bike setup",
            f"{race_name} gear list",
        ],
    }


def get_weather_history(location: str, race_date: str) -> dict:
    """
    Fetch historical weather for race location.
    Uses Open-Meteo historical API (free, no key needed).
    Note: Requires geocoding location to lat/lon first.
    """
    import requests
    from datetime import datetime, timedelta
    
    # This is a placeholder - would need geocoding service
    # For now, return structure for manual data entry
    return {
        "location": location,
        "race_date": race_date,
        "note": "Weather history lookup requires geocoding. Search for historical weather data manually or use weather APIs.",
        "suggested_queries": [
            f"{location} weather history {race_date}",
            f"{location} historical weather data",
            f"weather archive {location}",
        ]
    }


def get_race_results_queries(race_name: str) -> list:
    """Generate search queries for race results/timing data."""
    from datetime import datetime
    
    current_year = datetime.now().year
    last_year = current_year - 1
    
    return [
        f"{race_name} results {current_year}",
        f"{race_name} results {last_year}",
        f"{race_name} results athlinks",
        f"{race_name} results runsignup",
        f"{race_name} results bikereg",
        f"{race_name} official results",
        f"{race_name} DNF rate",
        f"{race_name} finish times",
        f"{race_name} timing results",
    ]


def research_race(race_name: str, folder: str):
    """Research a race using Claude with web search."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise ValueError("ANTHROPIC_API_KEY environment variable not set")
    
    client = anthropic.Anthropic(api_key=api_key)
    
    # Ultra-condensed prompt to avoid rate limits (30k tokens/min limit)
    prompt = f"""Research "{race_name}" gravel race. Training plan business - needs real intel, not hype.

CRITICAL: You MUST include 15-25 URLs from diverse sources. Research must be 2000+ words.

NO SLOP: No "amazing opportunity", "world-class", "crucial", "vital". Be specific: mile markers, quotes, real numbers.

REQUIRED SEARCHES (use web_search for each):
1. {race_name} site:reddit.com/r/gravelcycling (REQUIRED - find threads, include URLs)
2. {race_name} youtube race report (REQUIRED - include video URLs)
3. {race_name} site:trainerroad.com/forum (include URLs)
4. {race_name} official site (include URL)
5. {race_name} results 2024 (include results URL)

Extract: mile markers, forum quotes (with usernames), weather by year, DNF rates, equipment consensus.

Output sections (2000+ words total):
## OFFICIAL DATA
[Include official race URL]

## TERRAIN
[Specific details]

## WEATHER HISTORY
[By year with data]

## REDDIT DEEP DIVE
[Include Reddit thread URLs and quotes with usernames]

## SUFFERING ZONES
[Specific mile markers]

## DNF DATA
[From results with URL]

## EQUIPMENT
[Forum consensus with source URLs]

## LOGISTICS
[Practical details]

MUST include 15-25 URLs total. Reddit + YouTube URLs are REQUIRED. Be specific, not generic.
"""

    print(f"Researching {race_name}...")
    
    try:
        # Retry logic for rate limits
        max_retries = 3
        retry_delay = 60  # seconds
        
        model = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        for attempt in range(max_retries):
            try:
                response = client.messages.create(
                    model=model,
                    max_tokens=3000,
                    output_config={"effort": "low"},
                    tools=[{"type": "web_search_20250305", "name": "web_search"}],
                    messages=[{"role": "user", "content": prompt}]
                )
                break  # Success, exit retry loop
            except anthropic.RateLimitError as e:
                if attempt < max_retries - 1:
                    wait_time = retry_delay * (attempt + 1)
                    print(f"⚠️  Rate limit hit. Waiting {wait_time}s before retry {attempt + 2}/{max_retries}...")
                    time.sleep(wait_time)
                else:
                    raise  # Re-raise on final attempt
        
        # Extract text from response
        # When using web_search tools, response has multiple blocks: text, tool_use, tool_result
        # We need to extract ALL text blocks, not just the first one
        research_content = ""
        
        if not response.content:
            raise ValueError("API returned empty response content")
        
        # Extract all text blocks AND URLs from tool results
        urls_found = []
        for block in response.content:
            # Text blocks have a 'text' attribute
            if hasattr(block, 'text') and block.text:
                research_content += block.text
            # Some blocks might have type='text'
            elif hasattr(block, 'type') and block.type == 'text' and hasattr(block, 'text'):
                research_content += block.text
            # Tool result blocks might contain URLs
            elif hasattr(block, 'type') and 'tool_result' in str(block.type).lower():
                # Try to extract URLs from tool result content
                if hasattr(block, 'content'):
                    import json
                    try:
                        if isinstance(block.content, str):
                            # Look for URLs in tool result content
                            import re
                            tool_urls = re.findall(r'https?://[^\s\)\]\"\'<>]+', block.content)
                            urls_found.extend(tool_urls)
                    except Exception:
                        pass
        
        # If we found URLs in tool results but not in text, append them
        if urls_found and len(re.findall(r'https?://', research_content)) < 5:
            research_content += "\n\n## SOURCE URLs FROM SEARCH:\n"
            for url in urls_found[:20]:  # Limit to 20
                research_content += f"- {url}\n"
        
        # If still too short, check if we're missing blocks
        if len(research_content) < 1000:
            text_blocks = [b for b in response.content if hasattr(b, 'text') and b.text]
            total_text_chars = sum(len(b.text) for b in text_blocks if b.text)
            
            print(f"⚠️  Warning: Research content only {len(research_content)} chars")
            print(f"Response has {len(response.content)} total blocks")
            print(f"Found {len(text_blocks)} text blocks with total {total_text_chars} chars")
            
            # If we found text blocks but didn't extract them, that's a bug
            if total_text_chars > len(research_content):
                print(f"⚠️  Bug: Found {total_text_chars} chars in text blocks but only extracted {len(research_content)}")
                # Re-extract properly
                research_content = "".join(b.text for b in text_blocks if b.text)
            
            if len(research_content) < 1000:
                raise ValueError(f"Research too short ({len(research_content)} chars) - API may have returned insufficient content or tool use blocks only")
        
        # Check for URLs (should have sources)
        import re
        urls = re.findall(r'https?://[^\s\)\]\"\'<>]+', research_content)
        if len(urls) < 2:
            print(f"⚠️  Warning: Only {len(urls)} URLs found in research - may lack sources")
        
        # Add metadata header
        output = f"""---
race: {race_name}
folder: {folder}
researched_at: {datetime.now().isoformat()}
model: {model}
---

{research_content}
"""
        
        # Save to file
        output_path = Path(f"research-dumps/{folder}-raw.md")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(output)
        
        print(f"✓ Research saved to {output_path}")
        
        # Run quality checks
        try:
            import sys
            sys.path.insert(0, str(Path(__file__).parent))
            from quality_gates import run_all_quality_checks
            
            results = run_all_quality_checks(research_content, "research")
            if not results["overall_passed"]:
                print(f"⚠️  Quality issues detected:")
                for name in results["critical_failures"]:
                    check = results["checks"][name]
                    print(f"   - {name}: {check}")
                # Don't fail, but warn
        except ImportError:
            print("⚠️  Quality gates not available (skipping checks)")
        
        return output_path
        
    except Exception as e:
        print(f"✗ Research failed: {e}")
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--race", required=True, help="Race name")
    parser.add_argument("--folder", required=True, help="Output folder name")
    args = parser.parse_args()
    
    research_race(args.race, args.folder)

