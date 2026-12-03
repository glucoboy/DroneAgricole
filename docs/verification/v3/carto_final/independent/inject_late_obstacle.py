"""Injecte un obstacle natif dans une copie jetable du guide P75."""

from math import isclose
from pathlib import Path
import sys

import FreeCAD as App
import Part


root = Path(sys.argv[1]).absolute()
if root.name != 'copy' or root.parent.name != 'late-native-obstacle' or root.parent.parent.name != 'adversarial':
    raise ValueError('Copie de contrôle adverse attendue')
guide, = root.rglob('P75_Guide_Avionique_Prototype.FCStd')
document = App.openDocument(str(guide))
support = document.getObject('ResultatPassagesReprise')
if support is None or support.Shape.isNull():
    raise ValueError('Guide P75 natif absent')
obstacle = document.addObject('Part::Feature', 'VerificationObstacleApresGel')
obstacle.Shape = Part.makeBox(1., 1., 1., support.Shape.BoundBox.Center)
document.recompute()
if not obstacle.Shape.isValid() or not isclose(obstacle.Shape.Volume, 1., abs_tol=1e-10):
    raise ValueError('Obstacle adverse invalide')
App.ParamGet('User parameter:BaseApp/Preferences/Document').SetInt('CountBackupFiles', 0)
document.save()
App.closeDocument(document.Name)
print(guide.relative_to(root).as_posix(), 'VerificationObstacleApresGel', '1 mm3')
