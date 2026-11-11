"""Bounded parameters for the fixed native firmware commands."""
FAN = {'quiet': 2, 'normal': 0, 'strong': 1}
WATER = {'low': 2, 'normal': 0, 'high': 1, 'max': 3}
LEVEL_NAMES = {'fan': {'quiet': 'Quiet', 'normal': 'Normal', 'strong': 'Strong'},
               'water': {'low': 'Low', 'normal': 'Default', 'high': 'High', 'max': 'Max'}}
SPATIAL = {'goto', 'zone', 'forbidden'}
ACTIONS = {'clean', 'pause', 'dock', 'fan', 'water'} | SPATIAL


def validate(action, parameters):
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise ValueError('Параметры должны быть объектом')
    if action in LEVEL_NAMES:
        if set(parameters) != {'level'} or parameters['level'] not in LEVEL_NAMES[action]:
            raise ValueError('Неизвестный уровень')
    elif action in SPATIAL:
        if set(parameters) != {'map_version', 'points'} or not isinstance(parameters['map_version'], str):
            raise ValueError('Нужны точки и версия карты')
        points = parameters['points']
        expected = {'goto': {1}, 'zone': set(range(2, 11, 2)), 'forbidden': set(range(0, 61, 4))}[action]
        if not isinstance(points, list) or len(points) not in expected:
            raise ValueError('Неверное число точек')
        for point in points:
            if (not isinstance(point, list) or len(point) != 2 or
                    any(type(v) is not int or not -32767 <= v <= 32767 for v in point)):
                raise ValueError('Нужны ограниченные целочисленные координаты')
    elif action not in ACTIONS or parameters:
        raise ValueError('Неизвестная команда или параметры')
    return parameters


def argument(action, parameters):
    if action in LEVEL_NAMES:
        return LEVEL_NAMES[action][parameters['level']]
    if action in SPATIAL:
        return ','.join(str(v) for point in parameters['points'] for v in point)
    return ''
