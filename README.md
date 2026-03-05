# Libsolv Visualizer

A lightweight, web-based tool for visualizing `libsolv` and `zypper` solver test cases. It provides an interactive graph interface to explore package dependencies, identify unmet requirements, and analyze solver scenarios.

## Features

- **Interactive Dependency Graphs**: Powered by [Cytoscape.js](https://js.cytoscape.org/), allowing you to zoom, pan, and rearrange package nodes.
- **Dependency Chain Highlighting**: Click on a package to instantly see its entire dependency path (ancestors and descendants).
- **Unmet Requirement Detection**: Automatically identifies and highlights capabilities that cannot be satisfied by the current repository set.
- **Support for `susetags`**: Directly parses gzipped `susetags` repository metadata.
- **Solver Test Case Integration**: Designed to work with standard `zypper` solver test case folders containing `zypp-control.yaml`.

## Requirements

- Python 3.x
- `PyYAML` library

To install the required Python dependency:
```bash
pip install pyyaml
```

## Usage

Run the visualizer by pointing it to a `solverTestCase` directory:

```bash
python3 -m venv .
source ./bin/activate
pip install -r requirements.txt
python web_viz.py /path/to/solverTestCase/folder
```

By default, the server starts at `http://127.0.0.1:8080`. The tool will attempt to open your default web browser automatically.

### Within the Web Interface

- **Search**: Enter a package name to generate a graph centered on that package.
- **Load Full Map**: Attempts to load a graph containing all "root" packages (packages from the trial configuration and those with unmet dependencies).
- **Node Selection**: Click any node to view detailed information in the sidebar, including its full version (EVR), repository origin, requirements, and provided capabilities.

## How it Works

The tool acts as a bridge between `libsolv`'s diagnostic output and a modern web UI:
1. **Backend**: A Python-based `DependencyEngine` parses the `zypp-control.yaml` configuration and associated repository files.
2. **API**: A built-in HTTP server provides JSON endpoints for graph elements and package metadata.
3. **Frontend**: An HTML5/JavaScript interface renders the data using the `fcose` (Fast Compound Spring Embedder) layout for clear visualization of complex dependency networks.
