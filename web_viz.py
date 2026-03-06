import os
import sys
import gzip
import re
import yaml
import json
import webbrowser
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

class DependencyEngine:
    def __init__(self, folder_path):
        self.folder_path = folder_path
        self.packages = {}      # name -> latest_pkg_data
        self.provided_by = {}   # capability -> [list of pkg_names]
        self.config = {}
        self.load_from_yaml()

    def load_from_yaml(self):
        control_file = os.path.join(self.folder_path, "zypp-control.yaml")
        if not os.path.exists(control_file):
            print(f"Error: {control_file} not found.")
            return

        with open(control_file, 'r') as f:
            try:
                self.config = yaml.safe_load(f)
            except Exception as e:
                print(f"YAML Parse Error: {e}")
                return
        
        setup = self.config.get('setup', {})
        
        # Process System
        system_info = setup.get('system', {})
        if system_info and system_info.get('file'):
            self._parse_susetags(os.path.join(self.folder_path, system_info['file']), "@System")

        # Process Channels
        channels = setup.get('channels', [])
        for chan in channels:
            filename = chan.get('file')
            alias = chan.get('alias')
            if filename:
                full_path = os.path.join(self.folder_path, filename)
                if os.path.exists(full_path):
                    self._parse_susetags(full_path, alias)

    def _parse_susetags(self, full_path, alias):
        try:
            with gzip.open(full_path, 'rt', encoding='utf-8', errors='replace') as f:
                current_pkg = None
                current_tag = None
                
                for line in f:
                    line = line.strip()
                    if not line: continue
                    
                    if line.startswith('=Pkg:'):
                        parts = line[5:].split()
                        if len(parts) >= 1:
                            pkg_name = parts[0]
                            current_pkg = {
                                'name': pkg_name,
                                'evr': f"{parts[1]}-{parts[2]}" if len(parts) >= 3 else "",
                                'arch': parts[3] if len(parts) >= 4 else "",
                                'repository': alias,
                                'requires': [],
                                'provides': [pkg_name]
                            }
                            if pkg_name not in self.packages or alias == "@System":
                                self.packages[pkg_name] = current_pkg
                            self._add_provider(pkg_name, pkg_name)
                    
                    elif line == '+Req:': current_tag = 'requires'
                    elif line == '-Req:': current_tag = None
                    elif line == '+Prv:': current_tag = 'provides'
                    elif line == '-Prv:': current_tag = None
                    
                    elif current_tag and current_pkg:
                        cap_full = line
                        if current_tag == 'requires':
                            current_pkg['requires'].append(cap_full)
                        elif current_tag == 'provides':
                            current_pkg['provides'].append(cap_full)
                            self._add_provider(cap_full, current_pkg['name'])
                            cap_name = re.split(r'[ <>={]', line)[0].strip()
                            if cap_name != cap_full:
                                self._add_provider(cap_name, current_pkg['name'])
        except Exception as e:
            print(f"Error parsing {full_path}: {e}")

    def _add_provider(self, cap, pkg_name):
        if cap not in self.provided_by:
            self.provided_by[cap] = []
        if pkg_name not in self.provided_by[cap]:
            self.provided_by[cap].append(pkg_name)

    def generate_cytoscape_elements(self, root_packages, ignore_list=None, show_only_list=None):
        elements = []
        visited = set()
        added_edges = set()
        
        if ignore_list is None:
            ignore_list = set()
        else:
            ignore_list = set(ignore_list)
            
        if show_only_list:
            show_only_list = set(show_only_list)
            root_packages = [pkg for pkg in show_only_list if pkg in self.packages]
            if not root_packages:
                return elements
        else:
            show_only_list = set()

        def sanitize(s):
            return re.sub(r'[^a-zA-Z0-9_-]', '_', s)

        def add_node(pkg_name, recurse=True):
            if pkg_name in ignore_list: return False
            if pkg_name in visited: return True
            
            pkg = self.packages.get(pkg_name)
            if not pkg: return False

            # Limit total nodes to 500 for performance
            if len(visited) >= 500: return False

            visited.add(pkg_name)
            s_pkg_name = sanitize(pkg_name)
            is_system = pkg.get('repository') == "@System"
            
            elements.append({
                'data': {
                    'id': f"pkg_{s_pkg_name}",
                    'label': f"{pkg_name}\n{pkg.get('evr')}",
                    'type': 'system' if is_system else 'remote',
                    'pkg_name': pkg_name
                }
            })

            if not recurse: return True

            # Stop recursing deep if we already have many nodes
            should_recurse = len(visited) < 400

            for req in pkg.get('requires', []):
                if req.startswith('rpmlib('): continue
                
                providers = self.provided_by.get(req, [])
                if not providers:
                    cap_name = re.split(r'[ <>={]', req)[0].strip()
                    providers = self.provided_by.get(cap_name, [])

                if not providers:
                    s_req = sanitize(req)
                    unmet_id = f"unmet_{s_req}"
                    if unmet_id not in added_edges:
                        elements.append({
                            'data': {
                                'id': unmet_id,
                                'label': f"UNMET:\n{req}",
                                'type': 'unmet'
                            }
                        })
                        elements.append({
                            'data': {
                                'id': f"edge_{unmet_id}_{s_pkg_name}",
                                'source': unmet_id,
                                'target': f"pkg_{s_pkg_name}",
                                'req': req
                            }
                        })
                        added_edges.add(unmet_id)
                else:
                    for p in providers:
                        # Ensure target node exists before adding edge
                        if add_node(p, recurse=should_recurse):
                            s_p = sanitize(p)
                            p_id = f"pkg_{s_p}"
                            edge_key = f"edge_{s_p}_{s_pkg_name}"
                            if edge_key not in added_edges:
                                elements.append({
                                    'data': {
                                        'id': edge_key,
                                        'source': p_id,
                                        'target': f"pkg_{s_pkg_name}",
                                        'req': req
                                    }
                                })
                                added_edges.add(edge_key)
            return True

        for pkg_name in root_packages:
            add_node(pkg_name)

        return elements

    def get_full_testcase_roots(self):
        roots = set()
        trials = self.config.get('trials', [])
        for t in trials:
            for job in t.get('trial', []):
                name = job.get('name')
                if name and name in self.packages: roots.add(name)
        
        broken_count = 0
        for name, pkg in self.packages.items():
            if pkg.get('repository') != "@System": continue
            unmet = False
            for req in pkg.get('requires', []):
                cap_name = re.split(r'[ <>={]', req)[0].strip()
                if not self.provided_by.get(req) and not self.provided_by.get(cap_name):
                    unmet = True; break
            if unmet:
                roots.add(name); broken_count += 1
            if broken_count > 20: break 
        return list(roots)

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Zypper Solver Web Viz</title>
    <script src="https://cdnjs.cloudflare.com/ajax/libs/cytoscape/3.28.1/cytoscape.min.js"></script>
    <script src="https://unpkg.com/layout-base/layout-base.js"></script>
    <script src="https://unpkg.com/cose-base/cose-base.js"></script>
    <script src="https://unpkg.com/cytoscape-fcose/cytoscape-fcose.js"></script>
    <style>
        body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; margin: 0; padding: 0; display: flex; height: 100vh; overflow: hidden; }
        #sidebar { width: 320px; background: #ffffff; padding: 20px; box-shadow: 2px 0 10px rgba(0,0,0,0.1); z-index: 10; display: flex; flex-direction: column; }
        #cy { flex-grow: 1; height: 100%; background: #f8f9fa; }
        h2 { font-size: 1.4em; margin-top: 0; color: #333; }
        .search-container { display: flex; gap: 8px; margin-bottom: 15px; }
        input[type="text"] { flex-grow: 1; padding: 10px; border: 1px solid #ccc; border-radius: 4px; font-size: 1em; }
        button { padding: 10px 15px; cursor: pointer; background: #007bff; color: white; border: none; border-radius: 4px; font-size: 1em; font-weight: bold; transition: background 0.2s; }
        button:hover { background: #0056b3; }
        .btn-success { background: #28a745; width: 100%; margin-bottom: 20px; }
        .btn-success:hover { background: #218838; }
        #info { flex-grow: 1; overflow-y: auto; font-size: 0.95em; padding-right: 5px; }
        
        #ignoreSection { margin-top: 10px; margin-bottom: 15px; border-top: 1px solid #eee; padding-top: 10px; }
        #ignoreSection label { font-size: 0.85em; font-weight: bold; color: #666; display: block; margin-bottom: 5px; }
        #ignoreList { width: 100%; height: 60px; padding: 8px; border: 1px solid #ccc; border-radius: 4px; font-size: 0.9em; box-sizing: border-box; resize: vertical; }

        .info-pkg { font-weight: bold; font-size: 1.2em; color: #111; word-break: break-all; }
        .info-repo { color: #666; margin-bottom: 15px; font-size: 0.9em; }
        .info-section { font-weight: bold; margin-top: 15px; color: #444; border-bottom: 2px solid #eee; padding-bottom: 5px; margin-bottom: 5px;}
        .info-list { list-style-type: none; padding-left: 0; margin-top: 5px; margin-bottom: 15px; }
         .info-list li { padding: 5px 0; border-bottom: 1px solid #f1f1f1; word-break: break-all; }
         .badge-system { display: inline-block; padding: 3px 6px; background: #C8E6C9; color: #2E7D32; border-radius: 3px; font-size: 0.8em; margin-top: 5px; }
         .badge-remote { display: inline-block; padding: 3px 6px; background: #BBDEFB; color: #1565C0; border-radius: 3px; font-size: 0.8em; margin-top: 5px; }
         
         #showOnlySection { margin-top: 10px; margin-bottom: 15px; border-top: 1px solid #eee; padding-top: 10px; }
         #showOnlySection label { font-size: 0.85em; font-weight: bold; color: #666; display: block; margin-bottom: 5px; }
         #showOnlyList { width: 100%; height: 60px; padding: 8px; border: 1px solid #ccc; border-radius: 4px; font-size: 0.9em; box-sizing: border-box; resize: vertical; }
        
        /* Custom Scrollbar */
        ::-webkit-scrollbar { width: 8px; }
        ::-webkit-scrollbar-track { background: #f1f1f1; }
        ::-webkit-scrollbar-thumb { background: #c1c1c1; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #a8a8a8; }
        
        #loading { position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); display: none; background: rgba(0,0,0,0.7); color: white; padding: 15px 30px; border-radius: 5px; z-index: 100; font-size: 1.2em; }
    </style>
</head>
<body>
    <div id="sidebar">
        <h2>Zypper Web Viz</h2>
        <div class="search-container">
            <input type="text" id="searchInput" placeholder="Enter package name..." onkeypress="if(event.key === 'Enter') searchPackage()">
            <button onclick="searchPackage()">Search</button>
        </div>
        
        <div id="showOnlySection">
            <label for="showOnlyList">Show only (comma separated):</label>
            <textarea id="showOnlyList" placeholder="e.g. kernel, glibc" oninput="saveShowOnly()"></textarea>
        </div>

        <div id="ignoreSection">
            <label for="ignoreList">Nodes to Ignore (comma separated):</label>
            <textarea id="ignoreList" placeholder="e.g. kernel, glibc" oninput="saveIgnores()"></textarea>
        </div>

        <button class="btn-success" onclick="loadFullGraph()">Load Full Map (Roots)</button>
        <div id="info">
            <p style="color: #666; font-style: italic;">Select a node in the graph to see its details, dependencies, and what provides its capabilities.</p>
        </div>
    </div>
    <div id="cy"></div>
    <div id="loading">Loading Graph...</div>
    
    <script>
        cytoscape.use(cytoscapeFcose);
        
        function saveShowOnly() {
            localStorage.setItem('libsolv_viz_showonly', document.getElementById('showOnlyList').value);
        }

        function loadShowOnly() {
            let saved = localStorage.getItem('libsolv_viz_showonly');
            if (saved !== null) {
                document.getElementById('showOnlyList').value = saved;
            }
        }
        
        function saveIgnores() {
            localStorage.setItem('libsolv_viz_ignores', document.getElementById('ignoreList').value);
        }

        function loadIgnores() {
            let saved = localStorage.getItem('libsolv_viz_ignores');
            if (saved !== null) {
                document.getElementById('ignoreList').value = saved;
            }
        }

        loadShowOnly();
        loadIgnores();

        let cy = cytoscape({
            container: document.getElementById('cy'),
            wheelSensitivity: 0.2,
            style: [
                {
                    selector: 'node',
                    style: {
                        'label': 'data(label)',
                        'text-wrap': 'wrap',
                        'text-valign': 'center',
                        'text-halign': 'center',
                        'font-size': '11px',
                        'width': 'label',
                        'height': 'label',
                        'padding': '12px',
                        'shape': 'round-rectangle',
                        'background-color': '#E3F2FD',
                        'border-width': 2,
                        'border-color': '#1E88E5',
                        'color': '#111',
                        'transition-property': 'background-color, border-color, opacity',
                        'transition-duration': '0.2s'
                    }
                },
                {
                    selector: 'node[type="system"]',
                    style: { 'background-color': '#E8F5E9', 'border-color': '#43A047' }
                },
                {
                    selector: 'node[type="unmet"]',
                    style: { 'background-color': '#FFEBEE', 'border-color': '#E53935', 'shape': 'octagon', 'color': '#B71C1C' }
                },
                {
                    selector: 'edge',
                    style: {
                        'width': 2,
                        'line-color': '#B0BEC5',
                        'target-arrow-color': '#B0BEC5',
                        'target-arrow-shape': 'triangle',
                        'curve-style': 'bezier',
                        'opacity': 0.7,
                        'label': '', // Hidden by default
                        'font-size': '9px',
                        'text-rotation': 'autorotate',
                        'text-background-opacity': 1,
                        'text-background-color': '#fff',
                        'text-background-padding': '2px',
                        'transition-property': 'line-color, target-arrow-color, opacity, width, label',
                        'transition-duration': '0.2s'
                    }
                },
                {
                    selector: 'edge.incoming, edge.outgoing',
                    style: {
                        'label': 'data(req)',
                        'font-weight': 'bold'
                    }
                },
                {
                    selector: '.faded',
                    style: { 'opacity': 0.1 }
                },
                {
                    selector: 'node.highlighted',
                    style: { 'border-width': 4, 'border-color': '#FF8F00', 'z-index': 100 }
                },
                {
                    selector: 'edge.incoming',
                    style: { 'line-color': '#E53935', 'target-arrow-color': '#E53935', 'width': 3, 'opacity': 1, 'z-index': 10 }
                },
                {
                    selector: 'edge.outgoing',
                    style: { 'line-color': '#1E88E5', 'target-arrow-color': '#1E88E5', 'width': 3, 'opacity': 1, 'z-index': 10 }
                }
            ]
        });

        cy.on('tap', 'node', function(evt){
            let node = evt.target;
            
            cy.elements().removeClass('faded incoming outgoing highlighted');
            cy.elements().addClass('faded');
            
            node.removeClass('faded').addClass('highlighted');
            
            // Highlight entire dependency chains
            let ancestors = node.predecessors();
            let descendants = node.successors();

            ancestors.removeClass('faded');
            descendants.removeClass('faded');

            // Set specific classes for immediate edges
            node.incomers('edge').addClass('incoming');
            node.outgoers('edge').addClass('outgoing');
            
            // Also color the edges in the full path (optional, but helpful)
            ancestors.filter('edge').addClass('incoming');
            descendants.filter('edge').addClass('outgoing');

            updateInfoPanel(node);
        });

        cy.on('tap', function(evt){
            if(evt.target === cy){
                cy.elements().removeClass('faded incoming outgoing highlighted');
                document.getElementById('info').innerHTML = '<p style="color: #666; font-style: italic;">Select a node in the graph to see its details.</p>';
            }
        });

        function showLoading(show) {
            document.getElementById('loading').style.display = show ? 'block' : 'none';
        }

        function fetchGraph(url) {
            let showOnly = document.getElementById('showOnlyList').value.trim();
            if (showOnly) {
                let separator = url.includes('?') ? '&' : '?';
                url += separator + 'show_only=' + encodeURIComponent(showOnly);
            }
            
            let ignores = document.getElementById('ignoreList').value.trim();
            if (ignores) {
                let separator = url.includes('?') ? '&' : '?';
                url += separator + 'ignore=' + encodeURIComponent(ignores);
            }

            console.log("Fetching graph from: " + url);
            showLoading(true);
            fetch(url)
                .then(response => {
                    console.log("Response received, status: " + response.status);
                    if (!response.ok) {
                        return response.text().then(text => { throw new Error(`HTTP ${response.status}: ${text}`); });
                    }
                    return response.json();
                })
                .then(data => {
                    console.log("Data parsed, elements: " + data.length);
                    cy.elements().remove();
                    cy.add(data);
                    
                    console.log("Running layout...");
                    let layout = cy.layout({ 
                        name: 'fcose', 
                        quality: 'default',
                        randomize: true, 
                        animate: data.length < 200, 
                        fit: true,
                        nodeDimensionsIncludeLabels: true,
                        uniformNodeDimensions: false,
                        packComponents: true,
                        nodeSeparation: 400,
                        idealEdgeLength: 300,
                        nodeRepulsion: 100000,
                        gravity: 0.05
                    });
                    
                    layout.promiseOn('layoutstop').then(function(){
                        console.log("Layout finished");
                        showLoading(false);
                    });
                    
                    layout.run();
                })
                .catch(err => {
                    console.error("Fetch Error:", err);
                    showLoading(false);
                    alert("Error loading graph: " + err.message);
                });
        }

        function searchPackage() {
            let pkg = document.getElementById('searchInput').value.trim();
            if (pkg) {
                fetchGraph('/api/graph?pkg=' + encodeURIComponent(pkg));
            }
        }

        function searchFromLink(pkg) {
            document.getElementById('searchInput').value = pkg;
            searchPackage();
        }

        function loadFullGraph() {
            fetchGraph('/api/graph?full=1');
        }

        function updateInfoPanel(node) {
            let nodeId = node.data('id');
            if (nodeId.startsWith('pkg_')) {
                let pkgName = node.data('pkg_name');
                fetch('/api/pkg_info?pkg=' + encodeURIComponent(pkgName))
                    .then(res => res.json())
                    .then(data => {
                        if (data.error) {
                            document.getElementById('info').innerHTML = `<p>${data.error}</p>`;
                            return;
                        }
                        
                        let badgeClass = data.repository === '@System' ? 'badge-system' : 'badge-remote';
                        
                        let html = `<div class="info-pkg">${data.name}</div>`;
                        html += `<div class="info-repo">${data.evr} <br> <span class="${badgeClass}">${data.repository}</span></div>`;
                        
                        html += `<div class="info-section">Requires (Incoming Red)</div>`;
                        if (data.requires.length === 0) html += `<p style="color:#888; font-style:italic; margin:0;">None</p>`;
                        else {
                            html += `<ul class="info-list">`;
                            data.requires.forEach(req => { html += `<li>${req.replace(/</g, '&lt;').replace(/>/g, '&gt;')}</li>`; });
                            html += `</ul>`;
                        }

                        html += `<div class="info-section">Provides For (Outgoing Blue)</div>`;
                        if (data.provides.length === 0) html += `<p style="color:#888; margin:0;">None</p>`;
                        else {
                            html += `<ul class="info-list">`;
                            data.provides.forEach(prv => { html += `<li>${prv.replace(/</g, '&lt;').replace(/>/g, '&gt;')}</li>`; });
                            html += `</ul>`;
                        }
                        
                        document.getElementById('info').innerHTML = html;
                    });
            } else {
                document.getElementById('info').innerHTML = `<div class="info-pkg" style="color:#D32F2F;">Unmet Requirement</div><div style="margin-top:10px; font-family:monospace;">${nodeId.substring(6).replace(/</g, '&lt;').replace(/>/g, '&gt;')}</div>`;
            }
        }
    </script>
</body>
</html>
"""

class ServerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        print(f"Server: Received request for {self.path}")
        try:
            parsed_path = urllib.parse.urlparse(self.path)
            
            if parsed_path.path == '/':
                self.send_response(200)
                self.send_header('Content-type', 'text/html')
                self.end_headers()
                self.wfile.write(HTML_TEMPLATE.encode('utf-8'))
                print("Server: Served HTML template")
                
            elif parsed_path.path == '/api/graph':
                print("Server: Generating graph elements...")
                query = urllib.parse.parse_qs(parsed_path.query)
                elements = []
                
                show_only_list = []
                if 'show_only' in query:
                    raw_show_only = query['show_only'][0]
                    show_only_list = [p.strip() for p in raw_show_only.replace('\n', ',').split(',') if p.strip()]
                
                ignore_list = []
                if 'ignore' in query:
                    raw_ignore = query['ignore'][0]
                    ignore_list = [p.strip() for p in raw_ignore.replace('\n', ',').split(',') if p.strip()]
                
                if 'full' in query:
                    roots = engine.get_full_testcase_roots()
                    print(f"Server: Found {len(roots)} roots for full map")
                    elements = engine.generate_cytoscape_elements(roots, ignore_list=ignore_list, show_only_list=show_only_list)
                elif 'pkg' in query:
                    pkg_name = query['pkg'][0]
                    print(f"Server: Generating graph for package: {pkg_name}")
                    if pkg_name in engine.packages:
                        elements = engine.generate_cytoscape_elements([pkg_name], ignore_list=ignore_list, show_only_list=show_only_list)
                
                print(f"Server: Sending {len(elements)} elements to browser")
                self.send_response(200)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(elements).encode('utf-8'))
                
            elif parsed_path.path == '/api/pkg_info':
                query = urllib.parse.parse_qs(parsed_path.query)
                if 'pkg' in query:
                    pkg_name = query['pkg'][0]
                    pkg = engine.packages.get(pkg_name)
                    if pkg:
                        self.send_response(200)
                        self.send_header('Content-type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps(pkg).encode('utf-8'))
                        return
                
                self.send_response(404)
                self.send_header('Content-type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Package not found"}).encode('utf-8'))
                
            else:
                print(f"Server: Path not found: {parsed_path.path}")
                self.send_response(404)
                self.end_headers()
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"Server Error: {e}")
            self.send_response(500)
            self.send_header('Content-type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

    def log_message(self, format, *args):
        # Re-enable standard logging
        sys.stderr.write("%s - - [%s] %s\n" %
                         (self.address_string(),
                          self.log_date_time_string(),
                          format%args))

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python web_viz.py <path_to_solverTestCase_folder>")
        sys.argv.append("zypper.solverTestCase") # Default fallback

    folder = sys.argv[1]
    if not os.path.exists(folder):
        print(f"Error: Folder '{folder}' does not exist.")
        sys.exit(1)

    print(f"Parsing testcase data in {folder}...")
    engine = DependencyEngine(folder)
    print(f"Loaded {len(engine.packages)} packages.")

    port = 8080
    server = HTTPServer(('127.0.0.1', port), ServerHandler)
    url = f"http://127.0.0.1:{port}"
    print(f"\nStarting Web Visualizer Server at {url}")
    print("Press Ctrl+C to stop.")
    
    # Open browser automatically
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
        server.server_close()
