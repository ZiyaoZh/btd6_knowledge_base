import os
import time
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse, urlunparse
from bs4 import BeautifulSoup
import argparse
import json
from pathlib import Path
from collections import deque
import hashlib
from datetime import datetime, timezone


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


NOISY_NAMESPACES = (
    "特殊:",
    "模板:",
    "模块:",
    "分类:",
    "文件:",
    "MediaWiki:",
    "Widget:",
    "气球塔防6:",
)


class WikiSpider:
    def __init__(
        self,
        base_url,
        output_dir="wiki_data",
        max_pages=50,
        delay=0.5,
        enable_llm=False,
        resume=False,
        overwrite_existing=False,
    ):
        self.base_url = self.normalize_url(base_url)
        self.allowed_prefix = "https://wiki.biligame.com/btd6/"
        self.output_dir = output_dir
        self.max_pages = max_pages
        self.delay = delay
        self.enable_llm = enable_llm
        self.resume = resume
        self.overwrite_existing = overwrite_existing
        
        # 创建输出目录
        Path(self.output_dir).mkdir(parents=True, exist_ok=True)
        
        # 初始化会话
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError("缺少 requests 依赖，请先安装 requirements.txt") from exc

        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        })
        
        # 跟踪已访问的URL
        self.visited_urls = set()
        self.failed_urls = set()
        self.to_visit = deque([self.base_url])
        self.saved_files = set()  # 记录已保存的文件
        self.page_records = {}
        
        # 加载已保存的页面信息
        self.load_existing_data()
        
    def load_existing_data(self):
        """从metadata.json加载已爬取的页面信息"""
        metadata_file = os.path.join(self.output_dir, 'metadata.json')
        
        if os.path.exists(metadata_file):
            try:
                with open(metadata_file, 'r', encoding='utf-8') as f:
                    metadata = json.load(f)
                    
                # 只在resume模式下加载visited_urls，避免新扩展时的重复问题
                if self.resume and 'visited_urls' in metadata:
                    self.visited_urls = set(metadata['visited_urls'])
                    print(f"[Resume模式] 已加载 {len(self.visited_urls)} 个已爬取的页面")
                elif 'visited_urls' in metadata:
                    # 非resume模式：检查文件是否已存在，避免重复保存
                    self.saved_files = set(metadata.get('visited_urls', []))
                    print(f"已检测到 {len(self.saved_files)} 个已保存的文件")
                
                # 加载失败的URL（无论什么模式都加载）
                if 'failed_urls' in metadata:
                    self.failed_urls = set(metadata['failed_urls'])
                    print(f"已加载 {len(self.failed_urls)} 个失败的页面")

                if isinstance(metadata.get('pages'), dict):
                    self.page_records = metadata['pages']
                
            except Exception as e:
                print(f"加载metadata.json失败: {e}")
    
        
    def normalize_url(self, url, current_url=None):
        """Return one canonical URL for each Wiki article.

        Revision, redirect-control and tracking query strings used to create
        duplicate crawl records that all collided at ``index.php.html``.
        Canonical article URLs make source hashes stable for Markdown updates.
        """
        base = current_url or getattr(self, "base_url", url)
        absolute = urljoin(base, url)
        parsed = urlparse(absolute)
        path = parsed.path
        if path == "/btd6/index.php":
            title = parse_qs(parsed.query).get("title", [""])[0].strip()
            if title:
                encoded_title = quote(unquote(title), safe="/:()（）·•,，_-.!！")
                path = f"/btd6/{encoded_title}"
            else:
                return urlunparse(parsed._replace(fragment=""))
        elif path.startswith("/btd6/"):
            page_name = unquote(path[len("/btd6/") :])
            encoded_title = quote(page_name, safe="/:()（）·•,，_-.!！")
            path = f"/btd6/{encoded_title}"
        return urlunparse(parsed._replace(path=path, query="", fragment=""))

    def is_valid_url(self, url):
        """检查URL是否有效"""
        if not url:
            return False

        url = self.normalize_url(url)

        # 强约束：只允许抓取固定前缀下的页面
        if not url.startswith(self.allowed_prefix):
            return False
        
        parsed = urlparse(url)
        
        # 只爬取同域名的页面
        base_parsed = urlparse(self.base_url)
        if parsed.netloc != base_parsed.netloc:
            return False
        
        # 排除不需要的文件类型
        excluded_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.pdf', '.zip', '.exe']
        if any(url.lower().endswith(ext) for ext in excluded_extensions):
            return False
        
        page_name = unquote(parsed.path[len("/btd6/") :]).strip("/")
        if not page_name or any(
            part.startswith(NOISY_NAMESPACES) for part in page_name.split("/")
        ):
            return False

        # 排除某些特殊页面
        excluded_keywords = ['edit', 'history', 'diff', 'action=']
        if any(keyword in url.lower() for keyword in excluded_keywords):
            return False
        
        return True
    
    def extract_links(self, url, html_content):
        """从HTML内容中提取链接"""
        links = set()
        
        try:
            soup = BeautifulSoup(html_content, 'html.parser')
            
            # 从所有a标签提取链接
            for link in soup.find_all('a', href=True):
                href = link['href']
                
                # Resolve and canonicalize before de-duplication.
                absolute_url = self.normalize_url(href, current_url=url)
                
                if self.is_valid_url(absolute_url):
                    links.add(absolute_url)
        
        except Exception as e:
            print(f"提取链接时出错 {url}: {e}")
        
        return links
    
    def save_page(self, url, html_content):
        """保存网页内容到本地"""
        try:
            # 生成文件名
            url = self.normalize_url(url)
            parsed = urlparse(url)
            path_parts = parsed.path.strip('/').split('/')
            
            # 创建目录结构
            file_dir = os.path.join(self.output_dir, *path_parts[:-1])
            Path(file_dir).mkdir(parents=True, exist_ok=True)
            
            # 生成文件名
            if path_parts:
                filename = path_parts[-1] if path_parts[-1] else 'index'
            else:
                filename = 'index'
            
            if not filename.endswith('.html'):
                filename += '.html'
            
            file_path = os.path.join(file_dir, filename)
            file_path_obj = Path(file_path)
            relative_path = file_path_obj.relative_to(Path(self.output_dir)).as_posix()
            content_hash = hashlib.sha256(html_content.encode('utf-8')).hexdigest()
            existing_hash = ""
            changed = True

            if file_path_obj.exists():
                existing_bytes = file_path_obj.read_bytes()
                existing_hash = hashlib.sha256(existing_bytes).hexdigest()
                changed = existing_hash != content_hash
            existed_before = file_path_obj.exists()

            # 检查文件是否已存在
            if file_path_obj.exists() and not self.overwrite_existing:
                status = "unchanged" if not changed else "changed_not_written"
                previous_record = self.page_records.get(url, {})
                self.page_records[url] = {
                    "url": url,
                    "path": relative_path,
                    "sha256": existing_hash,
                    "latest_seen_sha256": content_hash,
                    "changed": changed,
                    "status": status,
                    "fetched_at": utc_now_iso(),
                    "overwritten": False,
                    "history": list(previous_record.get("history", []) or []),
                }
                print(f"⊘ 已存在: {file_path} ({status})")
                return True  # 返回True但不覆盖
            
            # 保存内容
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(html_content)

            previous_record = self.page_records.get(url, {})
            history = list(previous_record.get("history", []) or [])
            if existing_hash and changed:
                history.append(
                    {
                        "sha256": existing_hash,
                        "replaced_at": utc_now_iso(),
                    }
                )

            self.page_records[url] = {
                "url": url,
                "path": relative_path,
                "sha256": content_hash,
                "previous_sha256": existing_hash,
                "changed": changed,
                "status": "written" if changed else "unchanged_rewritten",
                "fetched_at": utc_now_iso(),
                "overwritten": existed_before,
                "history": history,
            }
            
            action = "更新" if existing_hash and changed else "保存"
            print(f"✓ {action}: {file_path}")
            return True
        
        except Exception as e:
            print(f"✗ 保存失败 {url}: {e}")
            return False
    
    def fetch_page(self, url):
        """获取网页内容"""
        try:
            response = self.session.get(url, timeout=10)
            response.encoding = 'utf-8'
            
            if response.status_code == 200:
                return response.text
            else:
                print(f"✗ 获取失败 {url}: 状态码 {response.status_code}")
                return None
        
        except Exception as e:
            print(f"✗ 网络错误 {url}: {e}")
            return None
    
    def save_metadata(self):
        """保存爬虫元数据"""
        metadata = {
            'base_url': self.base_url,
            'visited_count': len(self.visited_urls),
            'failed_count': len(self.failed_urls),
            'total_attempted': len(self.visited_urls) + len(self.failed_urls),
            'visited_urls': sorted(self.visited_urls),
            'failed_urls': sorted(self.failed_urls),
            'updated_at': utc_now_iso(),
            'overwrite_existing': self.overwrite_existing,
            'pages': self.page_records,
        }
        
        metadata_file = os.path.join(self.output_dir, 'metadata.json')
        with open(metadata_file, 'w', encoding='utf-8') as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)
        
        print(f"\n元数据已保存到: {metadata_file}")
    
    def run(self):
        """运行爬虫"""
        print(f"开始爬取: {self.base_url}")
        print(f"输出目录: {self.output_dir}")
        print(f"最大页面数: {self.max_pages}")
        print(f"请求延迟: {self.delay}秒")
        print(f"启用LLM: {self.enable_llm}")
        print(f"覆盖已有页面: {self.overwrite_existing}")
        if self.resume:
            print(f"运行模式: Resume (跳过已访问的页面)")
        else:
            print(f"运行模式: Expand (继续发现新链接)")
        print("-" * 50)
        
        while self.to_visit and len(self.visited_urls) < self.max_pages:
            url = self.to_visit.popleft()
            
            # 避免重复访问
            if url in self.visited_urls:
                continue
            
            self.visited_urls.add(url)
            
            print(f"\n[{len(self.visited_urls)}/{self.max_pages}] 正在爬取: {url}")
            
            # 获取页面内容
            html_content = self.fetch_page(url)
            if html_content is None:
                self.failed_urls.add(url)
                time.sleep(self.delay)
                continue
            
            # 保存页面
            self.save_page(url, html_content)
            
            # 提取链接
            links = self.extract_links(url, html_content)
            
            # 添加新链接到队列
            for link in links:
                if link not in self.visited_urls and link not in self.to_visit:
                    self.to_visit.append(link)
            
            print(f"  发现新链接: {len(links)}个")
            
            # 延迟请求
            time.sleep(self.delay)
        
        # 保存元数据
        self.save_metadata()
        
        print("\n" + "=" * 50)
        print(f"爬虫完成!")
        print(f"成功爬取: {len(self.visited_urls)}页")
        print(f"失败: {len(self.failed_urls)}页")
        print(f"待访问: {len(self.to_visit)}页")


def main():
    parser = argparse.ArgumentParser(description='BTD6 Wiki 爬虫')
    parser.add_argument('--url', default='https://wiki.biligame.com/btd6/%E9%A6%96%E9%A1%B5',
                        help='起始URL (默认: BTD6 wiki首页)')
    parser.add_argument('--output', default='wiki_data',
                        help='输出目录 (默认: wiki_data)')
    parser.add_argument('--max-pages', type=int, default=50,
                        help='最大爬取页面数 (默认: 50)')
    parser.add_argument('--delay', type=float, default=0.5,
                        help='请求延迟(秒) (默认: 0.5)')
    parser.add_argument('--enable-llm', action='store_true',
                        help='启用LLM相关功能')
    parser.add_argument('--resume', action='store_true',
                        help='Resume模式：跳过已访问的页面，只爬取新页面。默认为Expand模式：继续发现新链接')
    parser.add_argument('--overwrite-existing', action='store_true',
                        help='覆盖已存在的HTML文件，用于刷新已有wiki页面内容')
    
    args = parser.parse_args()
    
    spider = WikiSpider(
        base_url=args.url,
        output_dir=args.output,
        max_pages=args.max_pages,
        delay=args.delay,
        enable_llm=args.enable_llm,
        resume=args.resume,
        overwrite_existing=args.overwrite_existing,
    )
    
    spider.run()


if __name__ == '__main__':
    main()
