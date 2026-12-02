"""Captures comparables des documents sauvegardés, sans écriture sur les natifs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import traceback

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore
from pivy import coin


def settle(view):
    Gui.updateGui()
    loop = QtCore.QEventLoop()
    QtCore.QTimer.singleShot(800, loop.quit)
    loop.exec()
    view.redraw()


def image(view, path):
    settle(view)
    view.saveImage(str(path), 1800, 1100, 'White')
    if not path.is_file() or path.read_bytes()[:8] != b'\x89PNG\r\n\x1a\n':
        raise RuntimeError(f'Capture PNG absente : {path.name}')
    return dict(name=path.name, bytes=path.stat().st_size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def close_documents():
    for name in list(App.listDocuments()):
        if name in App.listDocuments():
            App.closeDocument(name)


def capture(path, label, directory, full_camera):
    document = App.openDocument(str(path))
    App.setActiveDocument(document.Name)
    view = Gui.getDocument(document.Name).activeView()
    view.setCameraType('Orthographic')
    view.viewAxonometric()
    if full_camera is None:
        view.fitAll()
        settle(view)
        full_camera = view.getCamera()
    else:
        view.setCamera(full_camera)
    support = document.getObject('ReferenceBox')
    if support is not None:
        support.ViewObject.ShapeColor = (0.95, 0.26, 0.08)
        support.Visibility = True
    full = image(view, directory / f'{label}_isometrique.png')

    assembly = document.getObject('Ensemble')
    energy = document.getObject('SA03_Prototype_Energie')
    for child in assembly.Group:
        child.Visibility = child == energy or child == support
    target = energy.LinkedObject
    for child in target.Group:
        child.Visibility = child.Name in ('Isolation', 'UART_isole')
    view.fitAll()
    camera = view.getCameraNode()
    center = coin.SbVec3f(-20, 50.75, 41)
    offset = camera.orientation.getValue().multVec(coin.SbVec3f(0, 0, 240))
    camera.position.setValue(center + offset)
    camera.focalDistance.setValue(240)
    camera.height.setValue(115)
    detail = image(view, directory / f'{label}_detail.png')
    return full_camera, [full, detail]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    report = dict(status='SCREENSHOTS_NOT_RUN', pid=os.getpid(), images=[], native_gui_opens=0,
                  save=False, freecad=App.Version(), detail_center_mm=[-20, 50.75, 41],
                  detail_height_mm=115, detail_projection='Orthographic', detail_visibility=['Isolation', 'UART_isole', 'ReferenceBox'])
    try:
        if hasattr(Gui, 'showMainWindow'):
            Gui.showMainWindow()
            Gui.getMainWindow().hide()
        version = f'v{App.Version()[0]}-{App.Version()[1]}'
        cables = Path(os.environ['APPDATA']) / 'FreeCAD' / version / 'Mod' / 'Cables'
        sys.path.insert(0, str(cables))
        for label, entry in [('avant', args.baseline), ('apres', args.candidate)]:
            if label == 'avant':
                camera = None
            try:
                camera, images = capture(entry, label, args.output, camera)
                report['images'] += images
                report['native_gui_opens'] += 1
            finally:
                close_documents()
        report['status'] = 'PASS'
        report['full_camera_coin'] = camera
    except Exception as error:
        report['error'] = str(error)
        traceback.print_exc()
    finally:
        report['documents_closed'] = not App.listDocuments()
        (args.output / 'captures.raw.json').write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        sys.stdout.flush()
        sys.stderr.flush()
    os._exit(0 if report['status'] == 'PASS' and report['documents_closed'] else 2)


if __name__ == '__main__':
    main()
