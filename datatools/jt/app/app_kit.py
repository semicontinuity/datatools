"""
Shared application harness for interactive JT JSON table viewers.

Loads JSON input and optional metadata, presentation, and state, enriches
them automatically, runs the TUI grid loop with resize/redraw handling,
supports print/watch modes, and routes navigation between applets.
"""
import json
import os
import signal
import sys
from dataclasses import dataclass
from json import JSONDecodeError
from typing import List, Callable, Optional, Any

from datatools.json.util import to_jsonisable
from datatools.jt.app.ng.jt_ng_grid_factory import do_make_grid
from datatools.jt.app.ng.jt_ng_grid import JtNgGrid
from datatools.jt.app.state import default_state
from datatools.jt.logic.auto_metadata import enrich_metadata
from datatools.jt.logic.auto_presentation import enrich_presentation
from datatools.jt.logic.auto_values_info import compute_column_values_info
from datatools.jt.model.data_bundle import DataBundle
from datatools.jt.model.exit_codes import EXIT_CODE_ESCAPE
from datatools.jt.model.exit_codes_mapping import KEYS_TO_EXIT_CODES
from datatools.jt.model.metadata import Metadata
from datatools.jt.model.presentation import Presentation
from datatools.jt.ui.ng.cell_renderer_colored import ColumnRendererColoredPlain, ColumnRendererColoredHash, \
    ColumnRendererColoredMapping
from datatools.jt.ui.ng.cell_renderer_dict_index import ColumnRendererDictIndexHashColored
from datatools.jt.ui.ng.cell_renderer_indicator import ColumnRendererIndicator
from datatools.jt.ui.ng.cell_renderer_seq_diagram_call import ColumnRendererSeqDiagramCall
from datatools.jt.ui.ng.cell_renderer_seq_diagram_call2 import ColumnRendererSeqDiagramCall2
from datatools.jt.ui.ng.cell_renderer_stripes_hashes import ColumnRendererStripesHashColored
from datatools.jt.ui.ng.cell_renderer_stripes_time_series import ColumnRendererStripesTimeSeries
from datatools.tui.grid_base import WGridBase
from datatools.tui.picotui_patch import get_screen_size, patch_picotui
from datatools.tui.picotui_util import with_raw_term, screen_unprepare, screen_prepare
from datatools.tui.terminal import with_raw_terminal
from datatools.tui.tui_fd import infer_fd_tui
from datatools.tui.treeview.tree_grid import TreeGrid
from datatools.util.dataclasses import dataclass_from_dict
from datatools.util.logging import debug
from datatools.util.meta_io import metadata_or_default, presentation_or_default, state_or_default, write_state_or_pass
from datatools.util.meta_io import write_presentation_or_pass, write_metadata_or_pass


@dataclass
class CmdLineParams:
    title: str = None
    stream_mode: bool = None
    watch_mode: bool = None
    compact: bool = None
    print: bool = None
    pretty_print: bool = None


# NB: we do not need to keep data_bundle; better to return state from run()
class Applet:
    g: WGridBase
    data_bundle: DataBundle
    popup: bool

    def __init__(self, app_id, g, data_bundle: DataBundle, popup: bool = False):
        self.app_id = app_id
        self.g = g
        self.data_bundle = data_bundle
        self.popup = popup
        signal.signal(signal.SIGWINCH, self.handle_sigwinch)

    def handle_sigwinch(self, signalNumber, frame):
        if isinstance(self.g, TreeGrid):
            # Coalesce signals without reading input or interrupting a redraw.
            self.g.pending_resize = self.resize
        else:
            self.resize()

    def resize(self):
        try:
            width, height = os.get_terminal_size(infer_fd_tui())
        except OSError:
            return
        if width <= 0 or height <= 0:
            return
        self.g.width = max(1, width - self.g.x)
        self.g.set_height(max(1, height - self.g.y))
        if isinstance(self.g, TreeGrid):
            self.g.dynamic_helper.screen_height = height
        visible_rows = max(1, self.g.rows_view_height)
        self.g.top_line = max(0, min(self.g.top_line, self.g.total_lines - visible_rows, self.g.cur_line))
        if self.g.cur_line >= self.g.top_line + visible_rows:
            self.g.top_line = self.g.cur_line - visible_rows + 1
        if isinstance(self.g, TreeGrid):
            self.g.x_shift = max(0, min(self.g.x_shift, self.g.document.width - self.g.width))
            self.g.clear()
        self.g.redraw()

    def redraw(self):
        self.g.redraw()

    def run(self):
        res = self.g.loop()
        exit_code = KEYS_TO_EXIT_CODES.get(res)
        self.data_bundle.state = self.g.state()
        return exit_code if exit_code is not None else EXIT_CODE_ESCAPE


def do_main(app_id, applet_f: Callable[[Any, Any, Any], Applet], grid_f, router, screen_size):
    params = parse_cmd_line_params(sys.argv)
    screen_width = screen_size[0]

    if not(params.print or params.pretty_print):
        fd_tui = infer_fd_tui()
        patch_picotui(fd_tui, fd_tui)

    def loop():
        exit_code = None
        data_bundle = None

        for orig_data in load_data(params):
            if len(orig_data) == 0:
                sys.exit(255)
            data_bundle = load_data_bundle(params, orig_data)

            if params.print or params.pretty_print:
                if params.pretty_print: print()

                the_grid = grid_f(
                    do_make_grid(data_bundle, JtNgGrid),
                    (screen_width, len(data_bundle.orig_data) + 1), data_bundle
                )
                the_grid.width = min(the_grid.width, screen_width)
                the_grid.cur_line = -1
                the_grid.interactive = False
                the_grid.redraw()

                if params.pretty_print: print()
                break
            else:
                exit_code = with_raw_term(
                    alt_screen=True,
                    f=lambda: app_loop(
                        applet_f, app_id, data_bundle, grid_f, router, screen_size
                    )
                )

        return exit_code, data_bundle

    exit_code, data_bundle = loop()
    store_data_bundle(data_bundle)
    return exit_code


def app_kit_main(applet_id, applet_f: Callable[[], Applet], grid_f, router: Callable[[Applet, int], Optional[Applet]]):
    screen_size = with_raw_terminal(get_screen_size)  # works only before patch(?) in 'long pipe'
    sys.exit(do_main(applet_id, applet_f, grid_f, router, screen_size))


def app_loop(applet_f: Callable[[Any, Any, Any], Applet], applet_id, data_bundle, grid_f, router, screen_size) -> int:
    the_grid = grid_f(do_make_grid(data_bundle, JtNgGrid), screen_size, data_bundle)
    a = applet_f(applet_id, the_grid, data_bundle)
    applet_stack = [a]
    prev_applet = None
    exit_code = 0

    while True:
        if prev_applet is not None:
            screen_unprepare(True, not prev_applet.popup)

        if not applet_stack:
            break
        the_applet = applet_stack.pop()

        screen_prepare(True, not the_applet.popup)
        try:
            exit_code = the_applet.run()
        except Exception as ex:
            screen_unprepare(True, not the_applet.popup)
            raise ex

        new_applet = router(the_applet, exit_code)

        prev_applet = the_applet
        if new_applet is None:  # means this applet does not launch sub-applet, i.e. terminates
            continue
        elif new_applet != the_applet:
            if new_applet.popup:
                prev_applet = None
            applet_stack.append(the_applet)  # was popped, restore
            applet_stack.append(new_applet)
    return exit_code


def load_data_bundle(params: CmdLineParams, orig_data: List) -> DataBundle:
    raw_metadata = metadata_or_default(default={})
    raw_presentation = presentation_or_default(default={})
    state = state_or_default(default=default_state())

    if len(raw_metadata) == 0 and len(raw_presentation) == 0 and params.compact:
        orig_data = [{'_': orig_data}]
    metadata = dataclass_from_dict(Metadata, raw_metadata, {'Metadata': Metadata})
    presentation = dataclass_from_dict(
        Presentation,
        raw_presentation,
        {
            'Presentation': Presentation,
            ColumnRendererColoredPlain.type: ColumnRendererColoredPlain,
            ColumnRendererColoredHash.type: ColumnRendererColoredHash,
            ColumnRendererColoredMapping.type: ColumnRendererColoredMapping,
            ColumnRendererDictIndexHashColored.type: ColumnRendererDictIndexHashColored,
            ColumnRendererIndicator.type: ColumnRendererIndicator,
            ColumnRendererSeqDiagramCall.type: ColumnRendererSeqDiagramCall,
            ColumnRendererSeqDiagramCall2.type: ColumnRendererSeqDiagramCall2,
            ColumnRendererStripesTimeSeries.type: ColumnRendererStripesTimeSeries,
            ColumnRendererStripesHashColored.type: ColumnRendererStripesHashColored
        }
    )

    debug('load_data_bundle', raw_presentation=type(raw_presentation))
    debug('load_data_bundle', presentation=type(presentation.columns))
    for k, p in presentation.columns.items():
        debug('load_data_bundle', k=k, _="------------------------------------------------")
        debug('load_data_bundle', p=p)

    if params.title is not None:
        presentation.title = params.title

    metadata = enrich_metadata(orig_data, metadata)
    values_info = compute_column_values_info(orig_data, metadata)
    presentation = enrich_presentation(orig_data, values_info, metadata, presentation)
    return DataBundle(orig_data, values_info, metadata, presentation, state)


def store_data_bundle(data_bundle: DataBundle):
    write_state_or_pass(data_bundle.state)
    write_presentation_or_pass(to_jsonisable(data_bundle.presentation))
    write_metadata_or_pass(to_jsonisable(data_bundle.metadata))


def load_data(params: CmdLineParams):
    if params.stream_mode:
        orig_data = []
        i = 0
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            try:
                j = json.loads(line)
            except JSONDecodeError:
                print(f"Cannot decode JSON line {i}: {line}", file=sys.stderr)
                sys.exit(255)
            orig_data.append(j)
            i += 1
        yield orig_data
    elif params.watch_mode:
        i = 0
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            try:
                yield json.loads(line)
            except JSONDecodeError:
                print(f"Cannot decode JSON line {i}: {line}", file=sys.stderr)
                sys.exit(255)
            i += 1
    else:
        data = sys.stdin.read()
        try:
            yield json.loads(data)
        except JSONDecodeError as e:
            print("Cannot decode JSON", file=sys.stderr)
            print(e, file=sys.stderr)
            sys.exit(255)


def parse_cmd_line_params(argv) -> CmdLineParams:
    params = CmdLineParams()
    a = 1
    while a < len(argv):
        if sys.argv[a] == '-t':
            a += 1
            params.title = sys.argv[a]
        elif sys.argv[a] == "-s":
            params.stream_mode = True
        elif sys.argv[a] == "-w":
            params.watch_mode = True
        elif sys.argv[a] == '-c':
            params.compact = True
        elif sys.argv[a] == '-p':
            params.print = True
        elif sys.argv[a] == '-P':
            params.pretty_print = True
        a += 1
    return params
