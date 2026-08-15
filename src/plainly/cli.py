"""
File: src/plainly/cli.py 
Description: plainly simple static site builder
Author: Brian Costantino
Last Updated: 08.2026
"""

import argparse
import datetime
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable
import htmlmin
import humanize
from jinja2 import Environment, FileSystemLoader
from importlib.metadata import version, metadata

DEV_SERVER_PORT = 8080
DEFAULT_SRC_DIR = "src"
DEFAULT_OUTPUT_DIR = "dist"

logger = logging.getLogger(__name__)

###################################################################
# custom jinja2 filters

def humanize_time_filter(value):
    if not isinstance(value, datetime.datetime):
        return value
    return humanize.naturaltime(value)


###################################################################
# build pipeline

def clean_directory(dir_path: str):
    """ delete all files and directories inside provided directory path """
    for filename in os.listdir(dir_path):
        file_path = os.path.join(dir_path, filename)
        try:
            if os.path.isfile(file_path) or os.path.islink(file_path):
                os.unlink(file_path)
            elif os.path.isdir(file_path):
                shutil.rmtree(file_path)
        except Exception as e:
            logger.error('Failed to delete %s. Reason: %s' % (file_path, e))

def remove_html_comments(html):
    """ remove \<!-- comments --> from HTML """ 
    return re.sub(r'<!--.*?-->', '', html, flags=re.DOTALL)

def remove_css_comments(css_content):
    # Remove CSS comments (/* ... */)
    css_content = re.sub(r'/\*.*?\*/', '', css_content, flags=re.DOTALL)
    return css_content

def remove_javascript_comments(js_content):
    # Remove single-line JavaScript comments (// ...)
    js_content = re.sub(r'//.*', '', js_content)
    # Remove multi-line JavaScript comments (/* ... */)
    js_content = re.sub(r'/\*.*?\*/', '', js_content, flags=re.DOTALL)
    return js_content

def remove_all_comments_from_html(html_string):
    # 1. Remove HTML comments
    html_string = remove_html_comments(html_string)

    # 2. Extract and clean CSS within <style> tags
    def clean_style_tags(match):
        css_content = match.group(1)
        cleaned_css = remove_css_comments(css_content)
        return f'<style>{cleaned_css}</style>'
    html_string = re.sub(r'<style>(.*?)</style>', clean_style_tags, html_string, flags=re.DOTALL)

    # 3. Extract and clean JavaScript within <script> tags
    def clean_script_tags(match):
        js_content = match.group(1)
        cleaned_js = js_content #remove_javascript_comments(js_content) # THIS IS BROKEN, its detecting https:// as comment even if included in string
        return f'<script>{cleaned_js}</script>'
    html_string = re.sub(r'<script>(.*?)</script>', clean_script_tags, html_string, flags=re.DOTALL)

    return html_string

def file_to_url(output_path, site_root="/"):
    """ convert file path to url path relative to site root path """
    # remove the output directory prefix
    rel_path = output_path #os.path.relpath(output_path, "output")
    # replace index.html in URLs with trailing slash
    if rel_path.endswith("index.html"):
        rel_path = rel_path[:-10]
    return site_root + rel_path.replace(os.path.sep, "/")

def build(src_dir: str, out_dir: str, 
          sitemap_base: str = None, rss_feed_url: str = None, other_args = None):
    """ full static site build pipeline entry point """

    # configure directory structure
    template_dir = os.path.join(src_dir, "templates")
    page_dir = os.path.join(src_dir, "pages")
    static_dir = os.path.join(src_dir, "static")
    logger.debug('expected directory structure:\n\ttemplates: %s\n\tpages: %s\n\tstatic: %s', template_dir, page_dir, static_dir)

    # set up Jinja2 environment
    env = Environment(loader=FileSystemLoader(template_dir))

    # add custom filters
    env.filters['humanize'] = humanize_time_filter

    # load blog content from rss feed if enabled
    blog_content = []
    if rss_feed_url:
        import feedparser
        logger.debug(f'downloading rss feed from \"{rss_feed_url}\"')
        feed = feedparser.parse(rss_feed_url)
        logger.info(f"got {len(feed.entries)} entries from {feed.feed.title} ({feed.feed.link})")

        for entry in feed.entries:
            img_src = None
            try:
                img_src = entry['media_thumbnail'][0]['url'].replace('=s72', '=s0')
            except: pass

            from email.utils import parsedate_to_datetime
            dateparse_funcs = [
                datetime.datetime.fromisoformat,        # first try ISO format
                parsedate_to_datetime,                  # try RFC 2822 format
            ]

            parsed_published_date = None
            for func in dateparse_funcs:
                try:
                    parsed_published_date = func(entry.published)
                except:
                    logger.debug(f'failed to parse feed published date with {func.__name__}')
                    continue

            blog_content.append({
                'title': entry.title,
                'url': entry.link,
                'summary': entry.summary,
                'date': parsed_published_date,
                'img_src': img_src
            })

    # recursively render pages
    output_paths = []
    for root, dirs, files in os.walk(page_dir):
        for file in files:
            if file.endswith(".html"):
                page_path = os.path.join(root, file)
                rel_dir = os.path.relpath(root, page_dir)
                rel_file = os.path.join(rel_dir, file) if rel_dir != "." else file
                rel_file_url = rel_file.replace(os.path.sep, '/')
                logger.debug(f'working on {rel_file_url}')

                with open(page_path, "r", encoding="utf-8") as f:
                    template_source = f.read()
                template = env.from_string(template_source)  # create template from string
                output_path = os.path.join(out_dir, rel_file)

                os.makedirs(os.path.dirname(output_path), exist_ok=True)
                with open(output_path, "w", encoding="utf-8") as out:
                    rendered_html = template.render({ 'path': rel_file_url, 'args': other_args, 'blog_content': blog_content })
                    try:
                        rendered_html = remove_all_comments_from_html(rendered_html)
                        rendered_html = htmlmin.minify(rendered_html, remove_empty_space=True)
                    except Exception as e:
                        logger.error('failed to minify %s, caught exception: %s', rel_file_url, e)
                    
                    out.write(rendered_html)
                    output_paths.append(rel_file_url)

    # copy static files
    if os.path.exists(static_dir):
        shutil.copytree(static_dir, os.path.join(out_dir, os.path.basename(static_dir)), dirs_exist_ok=True)

    # generate sitemap.xml
    # see https://www.sitemaps.org/protocol.html
    if sitemap_base:
        if not sitemap_base.endswith('/'):
            sitemap_base += '/'
        logger.debug('generating sitemap')

        # move index.html to front of list
        ii = output_paths.index('index.html')
        element_to_move = output_paths.pop(ii)
        output_paths.insert(0, element_to_move)
        output_paths = [p for p in output_paths if not 'error.html' in p]       # ignore error.html pages in sitemap

        sitemap_entries = [
            f"<url><loc>{file_to_url(url, sitemap_base)}</loc><lastmod>{datetime.datetime.today().date()}</lastmod></url>"
            for url in output_paths
        ]
        sitemap = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{''.join(sitemap_entries)}
</urlset> """
        with open(os.path.join(out_dir, "sitemap.xml"), "w") as f:
            f.write(sitemap)

#         robots = f"""User-Agent: *
# Disallow:

# Sitemap: {args.sitemap_base}sitemap.xml
# """
#         with open(os.path.join(OUTPUT_DIR, "robots.txt"), "w") as f:
#             f.write(robots)


###################################################################
# development tools

def watch_source_directory(src_dir_path: str, build_site: Callable):
    """ thread entry point to watch source directory for file changes """
    mtimes = {}

    while True:
        changed = False

        for root, _, files in os.walk(src_dir_path):
            for file in files:
                path = os.path.join(root, file)

                try:
                    mtime = os.path.getmtime(path)
                except FileNotFoundError:
                    continue

                if path not in mtimes:
                    mtimes[path] = mtime
                    continue

                if mtimes[path] != mtime:
                    mtimes[path] = mtime
                    changed = True

        if changed:
            logger.debug('detected change, triggering reload')
            build_site()

        time.sleep(1)

def run_dev_server(port: int, directory: str):
    """
    run simple python HTTP development server

    see https://docs.python.org/3/library/http.server.html#command-line-interface
    """

    if not os.path.isdir(directory):
        raise FileNotFoundError(f"directory not found at \"{directory}\"")

    #subprocess.run(["python", "-m", "http.server", str(port), "--directory", directory])
    from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
    from functools import partial

    handler = partial(SimpleHTTPRequestHandler, directory=directory)

    hostname = 'localhost'
    server = ThreadingHTTPServer((hostname, port), handler)
    logger.info('starting dev server on http://%s:%s', hostname, port)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("got keyboard interrupt, stopping dev server")
        return


###################################################################
# main script entry point

def main():
    """ main build script entry point """
    parser = argparse.ArgumentParser(
                    #prog=sys.argv[0],
                    #description='Build super simple static sites with Jinja2 templates')
                    description=metadata('plainly')['Summary'])

    parser.add_argument('src', nargs='?', default=DEFAULT_SRC_DIR, help='source code directory (default: %(default)s)')
    parser.add_argument('--version', action='version', version=version('plainly'), help='print version and exit')
    parser.add_argument('-v', '--verbose', action='store_true', help='print verbose output logs')
    parser.add_argument('-o', '--output', default=DEFAULT_OUTPUT_DIR, help='set build output directory (default: %(default)s)')
    parser.add_argument('-c', '--clean', action='store_true', help='if set, delete files from output directory before building')
    parser.add_argument('--run', action='store_true', help='if set, run basic http development server and change reloader thread')
    parser.add_argument('--sitemap-base', action='store', help='set base url for generated sitemap')
    parser.add_argument('--rss', action='store', dest='rss_feed_url', help='set url to download RSS feed')
    args, other_args = parser.parse_known_args()
    # print(args, other_args)
    
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s: %(message)s")

    # configure source and output directories
    src_dir = os.path.abspath(args.src)
    if not os.path.isdir(src_dir):
        logger.error('source directory (%s) doesn\'t exist, cannot proceed', src_dir)
        exit(1)
    out_dir = os.path.abspath(args.output)
    logger.debug('input directories:\n\tsrc: %s\n\toutput: %s', src_dir, out_dir)

    def _build_site():
        # delete old build directory before building
        if args.clean and os.path.isdir(out_dir):
            logger.info('cleaning up current build directory')
            clean_directory(out_dir)

        build(src_dir, out_dir, args.sitemap_base, args.rss_feed_url, other_args)
        logger.info(f"site generated in \"{out_dir}\"")
    _build_site()

    if args.run:
        # start separate thread to watch source directory for changes
        # if change detected, site will be rebuilt with _build_site callback
        watcher_thread = threading.Thread(
            target=lambda: watch_source_directory(src_dir, _build_site),
            daemon=True,
        )
        watcher_thread.start()

        # start static dev server in output directory
        run_dev_server(DEV_SERVER_PORT, out_dir)

# if __name__=='__main__':
#     main()


################################################################################
## Copyright (c) 2026 Brian Costantino 
## 
## Permission is hereby granted, free of charge, to any person obtaining
## a copy of this software and associated documentation files (the
## "Software"), to deal in the Software without restriction, including
## without limitation the rights to use, copy, modify, merge, publish,
## distribute, sublicense, and/or sell copies of the Software, and to
## permit persons to whom the Software is furnished to do so, subject to
## the following conditions:
## 
## The above copyright notice and this permission notice shall be
## included in all copies or substantial portions of the Software.
## 
## THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
## EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
## MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
## NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
## LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
## OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
## WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
################################################################################
