import abc
import json
import os
import sys
from collections import OrderedDict

from .backend import *
from .backup import *
from ..util import *

class BaseTweak(abc.ABC):
 def available(self):
  try:
   self.read()
   return True
  except:
   return False

 def getChoices(self):
  """Returns the list of possible values for multi-value tweaks, None for boolean tweaks"""
  return None

 @abc.abstractmethod
 def read(self):
  pass

 @abc.abstractmethod
 def strValue(self):
  pass


class BackupTweak(BaseTweak):
 def __init__(self, backup, name, checkValue):
  self._backup = backup
  self._name = name
  self._checkValue = checkValue

 def read(self):
  return self._backup.readProp(self._name)

 def available(self):
  try:
   data = self.read()
   if self._checkValue:
    return data in [self.onValue(), self.offValue()]
   else:
    return True
  except:
   return False

 def enabled(self):
  return self.read() == self.onValue()

 def setEnabled(self, enabled):
  self._backup.writeProp(self._name, self.onValue() if enabled else self.offValue())

 def strValue(self):
  return 'Enabled' if self.enabled() else 'Disabled'

 @abc.abstractmethod
 def offValue(self):
  pass

 @abc.abstractmethod
 def onValue(self):
  pass


class BooleanBackupTweak(BackupTweak):
 def __init__(self, backend, name):
  super(BooleanBackupTweak, self).__init__(backend, name, True)

 def offValue(self):
  return b'\x00'

 def onValue(self):
  return b'\x01'


class RecLimitTweak(BackupTweak):
 def __init__(self, backend):
  super(RecLimitTweak, self).__init__(backend, 'recLimit', False)

 def offValue(self):
  return bytearray([0, 29, 50]) # 29m50s

 def onValue(self):
  return bytearray([13, 1, 0]) # 13h01m00s

 def strValue(self):
  hours, minutes, seconds = bytearray(self.read())
  return '%dh %02dm %02ds' % (hours, minutes, seconds)


class RecLimit4kTweak(BackupTweak):
 def __init__(self, backend):
  super(RecLimit4kTweak, self).__init__(backend, 'recLimit4k', False)

 def offValue(self):
  return dump16le(5 * 60) # 5m00s

 def onValue(self):
  return dump16le(0x7fff) # 9h06m07s

 def strValue(self):
  limit = parse16le(self.read())
  hours = limit // 3600
  minutes = (limit - (hours * 3600)) // 60
  seconds = limit % 60
  return '%dh %02dm %02ds' % (hours, minutes, seconds)


class GenericBackupTweak(BackupTweak):
 """A boolean tweak with configurable on / off values"""
 def __init__(self, backup, name, onValue, offValue):
  super(GenericBackupTweak, self).__init__(backup, name, True)
  self._onValue = onValue
  self._offValue = offValue

 def offValue(self):
  return self._offValue

 def onValue(self):
  return self._onValue


class ChoiceBackupTweak(BaseTweak):
 """A backup property with a fixed set of named values"""
 def __init__(self, backup, name, choices):
  self._backup = backup
  self._name = name
  self._choices = choices

 def read(self):
  return self._backup.readProp(self._name)

 def available(self):
  try:
   return self.getValue() is not None
  except:
   return False

 def getChoices(self):
  return list(self._choices.keys())

 def getValue(self):
  value = self.read()
  for label, v in self._choices.items():
   if value == v:
    return label

 def setValue(self, label):
  if label not in self._choices:
   raise Exception('Unknown value: %s' % label)
  self._backup.writeProp(self._name, self._choices[label])

 def strValue(self):
  value = self.getValue()
  if value is not None:
   return value
  raw = self.read()
  if isinstance(raw, bytes):
   raw = ' '.join('%02x' % b for b in bytearray(raw))
  return 'Unknown (%s)' % raw


# Regions using the NTSC video system
NTSC_REGIONS = ['J1', 'JE3', 'U2', 'UC2', 'CA2', 'KR2', 'TW6']
# Regions using the PAL video system
PAL_REGIONS = ['AP2', 'AU2', 'CE', 'CE3', 'CE7', 'CEC', 'CEH', 'CN1', 'CN2', 'E32', 'E33', 'E37', 'E38', 'EA8', 'HK1', 'IN5', 'RU2', 'RU3']

def regionChoices():
 choices = OrderedDict()
 for region in NTSC_REGIONS:
  choices['%s (NTSC)' % region] = region
 for region in PAL_REGIONS:
  choices['%s (PAL)' % region] = region
 return choices


class LanguageTweak(BackupTweak):
 BACKUP_LANG_ENABLED = 1
 BACKUP_LANG_DISABLED = 2

 def __init__(self, backend):
  super(LanguageTweak, self).__init__(backend, 'language', False)

 def available(self):
  try:
   val = self.read()
   for v in bytearray(self.read()):
    if v not in [self.BACKUP_LANG_ENABLED, self.BACKUP_LANG_DISABLED]:
     return False
   self.offValue()
   return True
  except:
   return False

 def _getLangs(self, region):
  return bytearray([self.BACKUP_LANG_ENABLED if l else self.BACKUP_LANG_DISABLED for l in self._backup.getDefaultLanguages(region)])

 def offValue(self):
  region = self._backup.getRegion()
  return self._getLangs(region[region.index('_')+1:])

 def onValue(self):
  return self._getLangs('ALLLANG')

 def strValue(self):
  val = bytearray(self.read())
  return '%d / %d languages activated' % (sum(1 if l == self.BACKUP_LANG_ENABLED else 0 for l in val), len(val))


def _parseHexData(value):
 """Parses a hex string (e.g. "01" or "0d 01 00") to bytes"""
 if not isinstance(value, str):
  raise ValueError('Expected a hex string')
 try:
  return bytes(bytearray.fromhex(value))
 except ValueError:
  raise ValueError('Invalid hex string: %s' % value)


def _parseTweakEntry(backup, entry):
 """Parses a single custom tweak definition and registers its backup properties"""
 if not isinstance(entry, dict):
  raise ValueError('Expected an object')
 name = entry['name']
 if not isinstance(name, str) or not name:
  raise ValueError('Invalid name')
 desc = entry.get('description', name)

 props = entry['props']
 if not isinstance(props, list) or not props:
  raise ValueError('No props defined')
 propList = []
 for p in props:
  id = int(str(p['id']), 0)
  size = int(p['size'])
  if size <= 0:
   raise ValueError('Invalid prop size')
  propList.append((id, size))
 totalSize = sum(size for id, size in propList)
 if len(propList) == 1:
  backup.addProp(name, BackupProp(backup.dataInterface, propList[0][0], totalSize))
 else:
  backup.addProp(name, CompoundBackupProp(backup.dataInterface, propList))

 if 'values' in entry:
  choices = OrderedDict()
  for label, value in entry['values'].items():
   data = _parseHexData(value)
   if len(data) != totalSize:
    raise ValueError('Value "%s" must be %d bytes' % (label, totalSize))
   choices[label] = data
  if len(choices) < 2:
   raise ValueError('A choice tweak needs at least two values')
  return name, desc, ChoiceBackupTweak(backup, name, choices)
 elif 'on' in entry and 'off' in entry:
  on = _parseHexData(entry['on'])
  off = _parseHexData(entry['off'])
  if len(on) != totalSize or len(off) != totalSize:
   raise ValueError('On / off values must be %d bytes' % totalSize)
  return name, desc, GenericBackupTweak(backup, name, on, off)
 else:
  raise ValueError('Either "values" or "on" / "off" must be specified')


def _tweakFilePaths():
 scriptRoot = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)) + '/../..')
 paths = [os.path.join(scriptRoot, 'tweaks.json'), os.path.abspath('tweaks.json')]
 if getattr(sys, 'frozen', False):
  paths.append(os.path.join(os.path.dirname(sys.executable), 'tweaks.json'))
 seen = set()
 for path in paths:
  path = os.path.normpath(path)
  if path not in seen:
   seen.add(path)
   yield path


def loadCustomTweaks(backup, paths=None):
 """Loads custom tweak definitions from tweaks.json files"""
 for path in paths or _tweakFilePaths():
  if not os.path.isfile(path):
   continue
  try:
   with open(path) as f:
    entries = json.load(f)
   if not isinstance(entries, list):
    raise ValueError('Expected a list of tweaks')
  except Exception as e:
   print('Warning: Cannot load %s: %s' % (path, e))
   continue
  count = 0
  for entry in entries:
   try:
    name, desc, tweak = _parseTweakEntry(backup, entry)
    yield name, desc, tweak
    count += 1
   except Exception as e:
    label = entry.get('name', '?') if isinstance(entry, dict) else '?'
    print('Warning: Skipping tweak "%s" in %s: %s' % (label, path, e))
  if count:
   print('Loaded %d custom tweak(s) from %s' % (count, path))


class TweakInterface:
 def __init__(self, backend):
  self.backend = backend
  self._tweaks = OrderedDict()

  try:
   self.backupPatch = BackupPatchDataInterface(self.backend)
  except:
   self.backupPatch = None
   return

  backup = BackupInterface(self.backupPatch)
  self.addTweak('recLimit', 'Disable video recording limit', RecLimitTweak(backup))
  self.addTweak('recLimit4k', 'Disable 4K video recording limit', RecLimit4kTweak(backup))
  self.addTweak('language', 'Unlock all languages', LanguageTweak(backup))
  self.addTweak('palNtscSelector', 'Enable PAL / NTSC selector & warning', BooleanBackupTweak(backup, 'palNtscSelector'))
  self.addTweak('region', 'Region conversion (NTSC <-> PAL)', ChoiceBackupTweak(backup, 'region', regionChoices()))
  self.addTweak('usbAppInstaller', 'Enable USB app installer', BooleanBackupTweak(backup, 'usbAppInstaller'))
  for name, desc, tweak in loadCustomTweaks(backup):
   self.addTweak(name, desc, tweak)

 def addTweak(self, name, desc, tweak):
  self._tweaks[name] = (desc, tweak)

 def available(self, name):
  return self._tweaks[name][1].available()

 def enabled(self, name):
  return self._tweaks[name][1].enabled()

 def setEnabled(self, name, enabled):
  self._tweaks[name][1].setEnabled(enabled)

 def getValue(self, name):
  return self._tweaks[name][1].getValue()

 def setValue(self, name, value):
  self._tweaks[name][1].setValue(value)

 def strValue(self, name):
  return self._tweaks[name][1].strValue()

 def getTweaks(self):
  for name, (desc, tweak) in self._tweaks.items():
   if tweak.available():
    yield name, desc, tweak

 def apply(self):
  if self.backupPatch:
   patch = BackupPatchDataInterface(self.backend)
   patch.setPatch(self.backupPatch.getPatch())
   regionPatch = self.backupPatch.getRegionPatch()
   if regionPatch is not None:
    patch.setRegion(regionPatch)
   patch.setProtection(True)
   patch.apply()
