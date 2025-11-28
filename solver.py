import asyncio
import os
import json
import re
import tempfile
import shutil
import subprocess
import sys
import traceback
from typing import Any, Optional, Dict
import html2text

from playwright.async_api import async_playwright
import httpx
import openai

# Configure OpenAI
api_key = os.getenv("AIPROXY_TOKEN") or os.getenv("OPENAI_API_KEY")
base_url = "https://aiproxy.sanand.workers.dev/openai/v1" if os.getenv("AIPROXY_TOKEN") else None

if api_key:
    client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)
else:
    print("WARNING: No API key found. Agent functionality will fail.", flush=True)
    client = None

async def solve_quiz(url: str, email: str, secret: str):
    print(f"Starting quiz chain at {url}", flush=True)

    current_url = url
    visited_urls = set()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()

        while current_url:
            if current_url in visited_urls:
                print(f"Loop detected: {current_url} already visited. Stopping.", flush=True)
                break
            visited_urls.add(current_url)

            print(f"Navigating to {current_url}", flush=True)
            page = await context.new_page()

            try:
                await page.goto(current_url)
                await page.wait_for_load_state("networkidle")
                await asyncio.sleep(1)

                # Use html2text to preserve links
                content_html = await page.content()
                h = html2text.HTML2Text()
                h.ignore_links = False
                body_markdown = h.handle(content_html)

                print(f"Page text extracted (markdown). Length: {len(body_markdown)}", flush=True)

                task_data = parse_quiz_page(body_markdown)

                if not task_data:
                    print("Could not parse quiz page content.", flush=True)
                    break

                question = task_data['question']
                submit_url = task_data['submit_url']

                # Resolve relative URL
                if not submit_url.startswith('http'):
                    from urllib.parse import urljoin
                    submit_url = urljoin(current_url, submit_url)

                print(f"Question: {question}", flush=True)
                print(f"Submit URL: {submit_url}", flush=True)

                # Retry loop
                max_retries = 3
                retry_count = 0
                feedback = None

                while retry_count <= max_retries:
                    if not client and "demo" in current_url:
                        answer = "No API Key - Demo Mock Answer"
                        if retry_count > 0:
                            # If we are retrying in demo without API key, we can't do much.
                            print("Cannot retry without API key in demo.", flush=True)
                            break
                    else:
                        answer = await get_answer_from_agent(question, feedback)

                    print(f"Computed Answer (Attempt {retry_count+1}): {answer}", flush=True)

                    if answer is None:
                        # Execution failed locally
                        print("Execution failed. Retrying with feedback.", flush=True)
                        feedback = "Your previous code failed to execute or timed out. Please check syntax and logic."
                        retry_count += 1
                        continue

                    payload = {
                        "email": email,
                        "secret": secret,
                        "url": current_url,
                        "answer": answer
                    }

                    print(f"Submitting payload to {submit_url}", flush=True)
                    async with httpx.AsyncClient() as http_client:
                        response = await http_client.post(submit_url, json=payload, timeout=30.0)
                        print(f"Submission status: {response.status_code}", flush=True)
                        print(f"Submission response: {response.text}", flush=True)

                        if response.status_code == 200:
                            result = response.json()
                            if result.get("correct"):
                                print("Answer correct!", flush=True)
                                next_url = result.get("url")
                                if next_url:
                                    print(f"Next URL found: {next_url}", flush=True)
                                    current_url = next_url
                                else:
                                    print("No next URL. Quiz completed.", flush=True)
                                    current_url = None
                                break # Exit retry loop, outer loop continues to next URL
                            else:
                                reason = result.get('reason')
                                print(f"Answer incorrect. Reason: {reason}", flush=True)
                                feedback = f"The previous answer was incorrect. Reason: {reason}. Please try again."
                                retry_count += 1
                        else:
                            print(f"Submission failed with status {response.status_code}", flush=True)
                            break # Exit retry loop, maybe outer loop too?

                # If we exhausted retries or failed non-recoverably
                if retry_count > max_retries or (response.status_code != 200):
                     print("Max retries reached or error occurred. Moving to next quiz if available? No, stopping.", flush=True)
                     # In some cases, we might want to skip to next URL if provided in failure?
                     # The prompt says: "you may receive the next url to proceed to. If so, you can choose to skip..."
                     # If the response contained a URL even on failure, we should have parsed it.
                     # Let's check if 'result' exists and has 'url'
                     try:
                         result = response.json()
                         if result.get("url"):
                             print(f"Skipping to next URL: {result.get('url')}", flush=True)
                             current_url = result.get("url")
                         else:
                             break
                     except:
                         break

            except Exception as e:
                print(f"Error processing {current_url}: {e}", flush=True)
                traceback.print_exc()
                break
            finally:
                await page.close()

        await browser.close()

def parse_quiz_page(text: str) -> Optional[Dict[str, str]]:
    # Try different patterns for finding the submission URL
    patterns = [
        r'Post your answer to (https?://[^\s]+)',
        r'POST this JSON to (https?://[^\s]+)',
        r'submit to (https?://[^\s]+)',
        r'back to (/[^\s]+)',
        r'to (/[^\s]+)',
        r'Post your answer to (/[^\s]+)',
        r'POST this JSON to (/[^\s]+)',
        r'submit to (/[^\s]+)',
        # Markdown link patterns
        r'back to \[.*?\]\((.*?)\)',
        r'to \[.*?\]\((.*?)\)',
        r'submit to \[.*?\]\((.*?)\)',
        r'"url":\s*"(https?://[^\s]+)"'
    ]

    submit_url = None
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            submit_url = match.group(1).rstrip('.')
            break

    if not submit_url:
        return None

    # Handle relative URLs
    # This function doesn't know the base URL. We should handle it in the caller or pass it here.
    # But for now, we return what we found, and the caller should resolve it.

    return {
        "question": text,
        "submit_url": submit_url
    }

async def get_answer_from_agent(question: str, feedback: Optional[str] = None) -> Any:
    if not client:
        return "No API Key configured"

    feedback_text = ""
    if feedback:
        feedback_text = f"""
Previous Attempt Failed.
Feedback: {feedback}
Please correct your code based on this feedback.
"""

    prompt = f"""
You are an expert Python Data Scientist.
You are given a question or task description extracted from a webpage.
Your goal is to write a Python script that solves the problem and prints the answer to stdout.

The question text is:
---
{question}
---

{feedback_text}

Requirements:
1.  The script must be self-contained.
2.  If the task involves downloading a file, use `requests` or `httpx`. The file URL will be in the question text.
3.  If the task involves processing data (CSV, JSON, PDF), use `pandas`, `json`, or other standard libraries.
4.  Print ONLY the final answer to stdout. Do not print debug info.
5.  The answer should be formatted as requested (number, string, etc.).
6.  If the answer involves a specific format (e.g., specific number of decimal places), follow it.
7.  Do not include markdown formatting (like ```python) in your output, just the raw code.
    """

    try:
        completion = await client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a helpful coding assistant."},
                {"role": "user", "content": prompt}
            ],
            temperature=0
        )

        content = completion.choices[0].message.content

        # Robust code extraction
        # Look for code blocks
        code_match = re.search(r'```(?:python)?\n(.*?)```', content, re.DOTALL)
        if code_match:
            code = code_match.group(1)
        else:
            # Fallback: assume the whole content is code if no blocks found
            # but usually LLMs put code in blocks.
            code = content

        print("Generated Code:", flush=True)
        print(code, flush=True)

        with tempfile.TemporaryDirectory() as temp_dir:
            script_path = os.path.join(temp_dir, "solution.py")
            with open(script_path, "w") as f:
                f.write(code)

            # Use asyncio to run the subprocess non-blockingly
            process = await asyncio.create_subprocess_exec(
                sys.executable, script_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=temp_dir
            )

            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
                stdout = stdout.decode().strip()
                stderr = stderr.decode().strip()
            except asyncio.TimeoutError:
                process.kill()
                print("Execution Timed Out", flush=True)
                return None

            if process.returncode != 0:
                print(f"Execution Error: {stderr}", flush=True)
                return None

            output = stdout

            try:
                return json.loads(output)
            except:
                pass

            try:
                if '.' in output:
                    return float(output)
                return int(output)
            except:
                pass

            return output

    except Exception as e:
        print(f"Agent Error: {e}", flush=True)
        traceback.print_exc()
        return None
