"""Vues du témoin P0-B dans trois processus distincts : GUI, export, rendu."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import numpy as np


PROJECT = Path(__file__).resolve().parents[3]
ASSEMBLY = 'Ensemble/'
TEST_CABLE = 'AIRY_ETH'
AIRY_COLORS = {'AIRY': '#167c78', TEST_CABLE: '#215bd0',
               'AIRY_PWR': '#c35d24', 'AIRY_SYNC': '#7752ad'}
GLOBAL_COLORS = ('#818c9c', '#458284', '#767da8', '#517fae', '#977858', '#6a8192', '#4b7093')
BACKGROUND = (248, 250, 253)
INK = '#182a42'


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, data):
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def model(candidate, receipt_path):
    sys.path.insert(0, str(PROJECT))
    from convergence_manager.native import v3_carto_airy as airy

    private = PROJECT / '.runtime/v4'
    if not candidate.is_relative_to(private) or receipt_path != candidate.parent / 'build.json':
        raise ValueError('Une copie P0-B et son reçu de construction sont requis.')
    acceptance, closure, baseline = airy.sealed_source()
    receipt = airy.read(receipt_path)
    expected = receipt['written_sha256']
    difference = {name for name in baseline if baseline[name] != expected[name]}
    if set(expected) != set(baseline) or difference != {airy.FILES[TEST_CABLE]}:
        raise ValueError('Le reçu doit porter sur une seule reconstruction AIRY_ETH.')
    if airy.closure_hashes(candidate, expected) != expected:
        raise ValueError('Empreintes du candidat divergentes du reçu de construction.')
    return airy, acceptance, closure, expected


def mesh(shape, deflection_mm):
    vertices, triangles = shape.tessellate(deflection_mm)
    if not vertices or not triangles:
        raise RuntimeError('Tessellation vide.')
    return (np.asarray([(vertex.x, vertex.y, vertex.z) for vertex in vertices], dtype=np.float32),
            np.asarray(triangles, dtype=np.int32))


def export_meshes(candidate, receipt_path, output):
    started = perf_counter()
    airy, acceptance, closure, expected = model(candidate, receipt_path)
    arrays = {}
    manifest = []

    def store(key, items, deflection):
        chunks, cells = [], []
        offset = 0
        for path, shape in items:
            vertices, triangles = mesh(shape, deflection)
            if not np.all(np.isfinite(vertices)) or triangles.min() < 0 or triangles.max() >= len(vertices):
                raise ValueError(f'Tessellation invalide : {path}')
            chunks.append(vertices)
            cells.append(triangles + offset)
            offset += len(vertices)
        vertices, triangles = np.concatenate(chunks), np.concatenate(cells)
        arrays[key + '_vertices'] = vertices
        arrays[key + '_triangles'] = triangles
        manifest.append({'id': key, 'paths': [path for path, _ in items], 'deflection_mm': deflection,
                         'vertices': len(vertices), 'triangles': len(triangles),
                         'bounds_mm': [vertices.min(axis=0).tolist(), vertices.max(axis=0).tolist()]})

    try:
        assembly, opened, links, records, shapes, objects = airy.open_assembly(candidate, acceptance, closure,
                                                                                expected)
        cables = airy.inspect_cables(opened, records, shapes, objects)
        prefix = airy.ENTRY + '#' + ASSEMBLY
        groups = {}
        for path, shape in shapes.items():
            if path.startswith(prefix):
                subsystem = path.removeprefix(prefix).split('/', 1)[0]
                groups.setdefault(subsystem, []).append((path, shape))
        if len(groups) != 7:
            raise RuntimeError(f'Sous-assemblages visibles divergents : {list(groups)}')
        for subsystem, items in sorted(groups.items()):
            print(f'Tessellation globale {subsystem}, {len(items)} formes', flush=True)
            store(subsystem, items, 0.8)
        for name in AIRY_COLORS:
            path = airy.GROUP + name + '/Cable'
            store(name, [(path, shapes[path])], 0.035)
        selected = cables[TEST_CABLE]
        wire = airy.native.Part.getShape(assembly.getObject('Ensemble'),
                                         f'SA07_Prototype_Faisceaux.{TEST_CABLE}.Wire.', retType=0)
        if len(wire.Wires) != 1 or abs(wire.Length - selected['length_mm']) > 1e-8:
            raise RuntimeError('Le fil placé diffère de la mesure native.')
        arrays['ethernet_wire'] = np.asarray([airy.native.coordinates(p)
                                             for p in wire.Wires[0].discretize(Deflection=0.005)])
        terminals = np.asarray(selected['ends_world_mm'])
        ends = arrays['ethernet_wire'][[0, -1]]
        if min(np.linalg.norm(ends - terminals), np.linalg.norm(ends[::-1] - terminals)) > 1e-7:
            raise RuntimeError('Les extrémités de la projection diffèrent des ports CAO.')
    finally:
        airy.close_all()

    if airy.closure_hashes(candidate, expected) != expected:
        raise RuntimeError('La lecture des BRep a modifié la fermeture.')
    archive = output / 'native-meshes.npz'
    with archive.open('xb') as stream:
        np.savez_compressed(stream, **arrays)
    write(output / 'mesh-export.json', {
        'pid': os.getpid(), 'seconds': perf_counter() - started,
        'source': candidate.relative_to(PROJECT).as_posix(), 'build_receipt_sha256': sha256(receipt_path),
        'source_root_sha256': expected[airy.ENTRY], 'source_ethernet_sha256': expected[airy.FILES[TEST_CABLE]],
        'ethernet_length_mm': selected['length_mm'], 'ethernet_solid_brep_sha256': selected['cable_sha256'],
        'ethernet_wire_brep_sha256': selected['wire_sha256'], 'terminals_global_mm': terminals.tolist(),
        'documents': len(opened), 'links': len(links), 'occurrences': len(records), 'closure_intact': True,
        'units': 'mm', 'frame': 'racine FreeCAD Ensemble, matrices homogènes ligne par ligne',
        'archive': {'file': archive.name, 'sha256': sha256(archive)}, 'meshes': manifest,
    })


def capture_gui(candidate, receipt_path, output):
    import FreeCADGui as Gui

    started = perf_counter()
    airy, _, _, expected = model(candidate, receipt_path)
    native = airy.native
    native.cables_environment(gui=True)
    print('GUI FreeCAD initialisée ; ouverture de la copie sauvegardée', flush=True)
    try:
        assembly = native.App.openDocument(str(candidate / airy.ENTRY))
        native.complete_dependencies(assembly, candidate)
        documents = list(native.App.listDocuments().values())
        if len(documents) != 137 or len(airy.loaded_xlinks(candidate, documents)) != 375:
            raise RuntimeError('Fermeture de la session GUI incomplète.')
        cable = native.Part.getShape(assembly.getObject('Ensemble'),
                                     f'SA07_Prototype_Faisceaux.{TEST_CABLE}.Cable.', retType=0).copy()
        if cable.isNull() or not cable.Solids:
            raise RuntimeError('Solide Ethernet manquant dans la session GUI.')
        native.App.setActiveDocument(assembly.Name)
        view = Gui.activeDocument().activeView()
        view.viewAxonometric()
        view.fitAll()
        Gui.updateGui()
        view.saveImage(str(output / 'gui-global.png'), 1440, 1000, 'Current')
        native.App.closeDocument(assembly.Name)
        scene = native.App.newDocument('VueP0B')
        part = scene.addObject('Part::Feature', TEST_CABLE)
        part.Shape = cable
        part.ViewObject.ShapeColor = (0.13, 0.36, 0.81)
        scene.recompute()
        view = Gui.activeDocument().activeView()
        view.viewAxonometric()
        view.fitAll()
        Gui.updateGui()
        view.saveImage(str(output / 'gui-local.png'), 1440, 920, 'Current')
    finally:
        airy.close_all()
    if airy.closure_hashes(candidate, expected) != expected:
        raise RuntimeError('La session GUI a modifié la fermeture.')
    images = [verify_image(output / f'gui-{name}.png') for name in ('global', 'local')]
    write(output / 'gui-capture.json', {'status': 'CAPTURED', 'native_gui_screenshot': True,
                                       'source_ethernet_sha256': expected[airy.FILES[TEST_CABLE]],
                                       'seconds': perf_counter() - started, 'images': images})


def verify_image(path, crop=None):
    from PIL import Image

    with Image.open(path) as image:
        width, height = image.size
        pixels = np.asarray(image.convert('RGB') if crop is None else image.convert('RGB').crop(crop))
    borders = np.concatenate((pixels[:, :12], pixels[:, -12:]), axis=1)
    background = np.median(borders, axis=1, keepdims=True)
    foreground = float(np.mean(np.max(np.abs(pixels.astype(int) - background), axis=2) > 16))
    variation = float(np.std(pixels.astype(float).mean(axis=2)))
    if width < 640 or height < 400 or not 0.005 < foreground < 0.8 or variation < 3:
        raise RuntimeError(f'Vue vide ou illisible : {path}, {foreground=}, {variation=}')
    return {'file': path.name, 'sha256': sha256(path), 'size_px': [width, height],
            'image_bytes': path.stat().st_size, 'foreground_fraction': foreground,
            'luminance_stddev': variation, 'tested_crop_px': crop}


def render_surface(data, layers, fit, destination, title, caption, scale_mm):
    from PIL import Image, ImageDraw, ImageFont
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy

    width, height = 1440, 900
    renderer = vtk.vtkRenderer()
    renderer.SetBackground(*(value / 255 for value in BACKGROUND))
    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.SetMultiSamples(0)
    window.SetSize(width, height)
    window.AddRenderer(renderer)

    for key, rgb, opacity in layers:
        vertices, triangles = data[key + '_vertices'], data[key + '_triangles']
        points = vtk.vtkPoints()
        points.SetData(numpy_to_vtk(vertices))
        cells = vtk.vtkCellArray()
        offsets = np.arange(0, 3 * (len(triangles) + 1), 3, dtype=np.int64)
        cells.SetData(numpy_to_vtkIdTypeArray(offsets, deep=True),
                      numpy_to_vtkIdTypeArray(triangles.ravel().astype(np.int64), deep=True))
        surface = vtk.vtkPolyData()
        surface.SetPoints(points)
        surface.SetPolys(cells)
        mapper = vtk.vtkPolyDataMapper()
        mapper.SetInputData(surface)
        actor = vtk.vtkActor()
        actor.SetMapper(mapper)
        material = actor.GetProperty()
        material.SetColor(*(int(rgb[i:i + 2], 16) / 255 for i in (1, 3, 5)))
        material.SetAmbient(0.35)
        material.SetDiffuse(0.75)
        material.SetInterpolationToPhong()
        material.SetOpacity(opacity)
        renderer.AddActor(actor)

    normal = np.array([0.85, -1.32, 1.05])
    normal /= np.linalg.norm(normal)
    right = np.cross([0, 0, 1], normal)
    right /= np.linalg.norm(right)
    vertical = np.cross(normal, right)
    basis = np.stack((right, vertical, normal), axis=1)
    extents = []
    for key in fit:
        points = data[key + '_vertices'] @ basis
        extents.append([points.min(axis=0), points.max(axis=0)])
    minimum = np.min([row[0] for row in extents], axis=0)
    maximum = np.max([row[1] for row in extents], axis=0)
    focal = basis @ ((maximum + minimum) / 2)
    spans = maximum - minimum
    scale = 0.58 * max(spans[1], spans[0] * height / width)
    camera = renderer.GetActiveCamera()
    camera.SetPosition(*(focal + (spans.max() + 1000) * normal))
    camera.SetFocalPoint(*focal)
    camera.SetViewUp(*vertical)
    camera.ParallelProjectionOn()
    camera.SetParallelScale(scale)
    renderer.ResetCameraClippingRange()
    window.Render()
    capture = vtk.vtkWindowToImageFilter()
    capture.SetInput(window)
    capture.ReadFrontBufferOff()
    capture.Update()
    raw = vtk_to_numpy(capture.GetOutput().GetPointData().GetScalars()).reshape(height, width, -1)
    frame = Image.fromarray(np.ascontiguousarray(raw[::-1])).convert('RGB')
    window.Finalize()

    output = Image.new('RGB', (width, height + 112), BACKGROUND)
    output.paste(frame, (0, 80))
    draw = ImageDraw.Draw(output)
    heading = ImageFont.truetype('segoeuib.ttf', 34)
    caption_font = ImageFont.truetype('segoeui.ttf', 20)
    draw.text((36, 18), title, font=heading, fill=INK)
    draw.text((37, 61), caption, font=caption_font, fill=INK)
    px_per_mm = height / (2 * scale)
    left, top = 43, height + 62
    length = scale_mm * px_per_mm
    draw.line((left, top, left + length, top), fill=INK, width=3)
    for x in (left, left + length):
        draw.line((x, top - 5, x, top + 5), fill=INK, width=3)
    draw.text((left + length + 10, top - 13), f'{scale_mm} mm', font=caption_font, fill=INK)
    origin = np.array([width - 72, height + 45])
    draw.ellipse((*tuple(origin - 3), *tuple(origin + 3)), fill=INK)
    for name, vector, color in zip('XYZ', basis[:, :2], ('#ac303b', '#267d50', '#2662ad')):
        tip = origin + vector * np.array([45, -45])
        draw.line((tuple(origin), tuple(tip)), fill=color, width=3)
        draw.text(tuple(tip + [2, -13]), name, font=caption_font, fill=color)
    with destination.open('xb') as stream:
        output.save(stream, format='PNG')
    return {**verify_image(destination, (0, 92, width, height - 12)),
            'view': 'axonométrie orthographique', 'pixels_per_mm': px_per_mm,
            'scale_bar_mm': scale_mm, 'scale_bar_px': length, 'camera_focal_mm': focal.tolist(),
            'camera_axes_columns': basis.tolist(), 'layers': [key for key, _, _ in layers]}


def projection(data, metadata, destination):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    vertices = data[TEST_CABLE + '_vertices']
    triangles = data[TEST_CABLE + '_triangles']
    wire = data['ethernet_wire']
    terminals = np.asarray(metadata['terminals_global_mm'])
    figure, axis = plt.subplots(figsize=(11, 6), dpi=120, layout='constrained')
    axis.tripcolor(vertices[:, 0], vertices[:, 1], triangles, np.ones(len(vertices)),
                   shading='flat', cmap='Blues', vmin=0.0, vmax=2.0)
    axis.plot(wire[:, 0], wire[:, 1], color=INK, linewidth=1.6, label='Axe WireFlex')
    axis.scatter(terminals[:, 0], terminals[:, 1], color='#bd4c39', zorder=3, label='Extrémités CAO')
    axis.set(title='AIRY_ETH · Projection XY de secours', xlabel='X global (mm)', ylabel='Y global (mm)',
             aspect='equal', xlim=(vertices[:, 0].min() - 10, vertices[:, 0].max() + 10),
             ylim=(vertices[:, 1].min() - 8, vertices[:, 1].max() + 8))
    axis.grid(color='#dbe4ec')
    axis.legend(loc='lower left')
    with destination.open('xb') as stream:
        figure.savefig(stream, format='png')
    plt.close(figure)
    return {**verify_image(destination), 'view': 'projection XY', 'axis_units': 'mm'}


def render_meshes(output):
    from PIL import __version__ as pillow_version
    import matplotlib
    import vtk

    started = perf_counter()
    metadata = json.loads((output / 'mesh-export.json').read_bytes())
    archive = output / metadata['archive']['file']
    if sha256(archive) != metadata['archive']['sha256']:
        raise ValueError('L’empreinte des maillages diffère de leur reçu d’export.')
    with np.load(archive, allow_pickle=False) as arrays:
        data = dict(arrays)
    subsystems = [row['id'] for row in metadata['meshes'] if row['id'].startswith('SA')]
    global_layers = list(zip(subsystems, GLOBAL_COLORS, [1.0] * len(GLOBAL_COLORS)))
    local_layers = [(key, color, 1.0 if key == TEST_CABLE else 0.23) for key, color in AIRY_COLORS.items()]
    images = [
        render_surface(data, global_layers, subsystems, output / 'global.png',
                       'Prototype cartographe · Vue globale',
                       'Solides visibles de l’assemblage sauvegardé et rouvert · BRep tessellés', 100),
        render_surface(data, local_layers, [TEST_CABLE], output / 'local.png',
                       'AIRY_ETH · Reconstruction témoin',
                       'Ethernet en bleu · Autres câbles AIRY en transparence · BRep rouverts', 20),
        projection(data, metadata, output / 'projection-xy.png'),
    ]
    write(output / 'render-evidence.json', {
        'native_gui_screenshot': False, 'units': 'mm', 'frame': metadata['frame'],
        'mesh_export_sha256': sha256(output / 'mesh-export.json'), 'mesh_archive_sha256': sha256(archive),
        'source_ethernet_sha256': metadata['source_ethernet_sha256'], 'render_pid': os.getpid(),
        'seconds': perf_counter() - started, 'versions': {'VTK': vtk.vtkVersion.GetVTKVersion(),
            'NumPy': np.__version__, 'Pillow': pillow_version, 'Matplotlib': matplotlib.__version__},
        'images': images,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest='phase', required=True)
    for phase in ('export', 'gui'):
        command = subcommands.add_parser(phase)
        command.add_argument('candidate', type=Path)
        command.add_argument('build_receipt', type=Path)
        command.add_argument('output', type=Path)
    subcommands.add_parser('render').add_argument('output', type=Path)
    args = parser.parse_args()
    output = args.output.resolve(strict=True)
    if not output.is_relative_to(PROJECT / '.runtime/v4'):
        raise ValueError('Les vues doivent rester dans .runtime/v4.')
    if args.phase == 'render':
        render_meshes(output)
    else:
        action = export_meshes if args.phase == 'export' else capture_gui
        action(args.candidate.resolve(strict=True), args.build_receipt.resolve(strict=True), output)


if __name__ == '__main__':
    main()
