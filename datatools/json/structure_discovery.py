"""
JSON structure discovery: infers a descriptor of the shape of JSON data.

Provides descriptor types and the Discovery class used by other datatools
tools to analyze JSON values. When run as a script, reads JSON from STDIN
and writes its object descriptor as JSON to STDOUT.
"""

from dataclasses import dataclass
from typing import Optional, List, Dict, Tuple, Hashable

from datatools.util.logging import debug


@dataclass
class Descriptor:
    def is_any(self) -> bool:
        return type(self) is AnyDescriptor

    def is_primitive(self) -> bool:
        return type(self) is PrimitiveDescriptor

    def is_array(self) -> bool:
        return self.is_uniform()

    def is_uniform(self) -> bool:
        pass

    def is_list(self) -> bool:
        pass

    def is_dict(self) -> bool:
        pass

    def merge_with(self, o) -> 'Descriptor':
        pass

    def merge_with_descriptors(self, descriptors: List['Descriptor']) -> 'Descriptor':
        descriptor0 = self
        for d in descriptors[1:]:
            descriptor0 = descriptor0.merge_with(d)
        return descriptor0

    @staticmethod
    def merge(descriptors: List['Descriptor']) -> 'Descriptor':
        debug("Descriptor.merge")
        assert len(descriptors) > 0

        descriptor0 = descriptors[0]
        if len(descriptors) == 1 or type(descriptor0) == AnyDescriptor:
            return descriptor0

        for d in descriptors:
            debug("Descriptor.merge", d=d)

            if d is descriptor0:
                continue
            if type(d) != type(descriptor0):
                return AnyDescriptor()

        descriptor = descriptor0.merge_with_descriptors(descriptors[1:])
        debug("Descriptor.merge", descriptor=descriptor)
        return descriptor


@dataclass
class AnyDescriptor(Descriptor):
    def merge_with(self, o) -> 'AnyDescriptor':
        return self


@dataclass
class PrimitiveDescriptor(Descriptor):
    primitive: str

    def __eq__(self, o) -> bool:
        return type(o) is type(self) and self.primitive == o.primitive

    def merge_with(self, o) -> 'Descriptor':
        if type(o) != PrimitiveDescriptor or self.primitive != o.primitive:
            return AnyDescriptor()
        return self


@dataclass
class MappingDescriptor(Descriptor):
    """ Descriptor for any complex type: list or dict """
    entries: Dict[Hashable, Descriptor]

    kind: str
    """ Kind of mapping: list or dict """

    uniform: bool
    length: Optional[int] = None

    def merge_with_descriptors(self, descriptors: List['MappingDescriptor']) -> 'Descriptor':
        descriptor0 = self
        if self.kind == 'dict' and all(d.kind == 'dict' for d in descriptors):
            counter = 0
            merged_items = {}

            def put_entries(d):
                nonlocal counter
                for k, v in d.entries.items():
                    counter += 1
                    existing = merged_items.get(k)
                    if existing is None:
                        merged_items[k] = v
                    else:
                        merged_items[k] = existing.merge_with(v)

            put_entries(descriptor0)
            for d in descriptors:
                put_entries(d)

            if len(merged_items) == 0:
                return MappingDescriptor(merged_items, 'dict', False, 0)
            fill_ratio = counter / ((1 + len(descriptors)) * len(merged_items))
            if fill_ratio >= 0.75:
                return MappingDescriptor(merged_items, 'dict', True, len(merged_items))
            else:
                return AnyDescriptor()

        else:
            if type(descriptor0) is AnyDescriptor:
                return AnyDescriptor()

            for d in descriptors:
                if type(d) is AnyDescriptor or type(descriptor0) is AnyDescriptor or d.kind != descriptor0.kind:
                    return AnyDescriptor()
                descriptor0 = descriptor0.merge_with(d)

        return descriptor0

    def merge_with(self, o) -> Descriptor:
        if o is self:
            return self
        if type(o) != MappingDescriptor or self.kind != o.kind:
            return AnyDescriptor()

        if self.kind == 'list':
            if self.uniform and o.uniform:
                merged = self.entries[0].merge_with(o.entries[0])
                return MappingDescriptor(
                    {0: merged}, 'list', True, self.length if self.length == o.length else None
                )
            else:
                return MappingDescriptor(
                    {0: AnyDescriptor()}, 'list', False, None
                )

        if self.kind == 'dict':
            if self.entries.keys() == o.entries.keys():
                merged_items = {k: v.merge_with(o.entries[k]) for k, v in self.entries.items()}
                array = self.entries == merged_items
                return MappingDescriptor(
                    merged_items, 'dict', array, self.length if self.length == o.length else None
                )

        return AnyDescriptor()

    def is_dict(self) -> bool:
        return self.kind == 'dict'

    def is_list(self) -> bool:
        return self.kind == 'list'

    def is_uniform(self) -> bool:
        return self.uniform

    @property
    def item(self):
        for v in self.entries.values():
            return v

    def item_is_uniform(self) -> bool:
        return self.item.is_uniform()

    def item_is_dict(self) -> bool:
        return self.item.is_dict()

    def is_not_empty(self) -> bool:
        return bool(self.entries)

    def items(self):
        return self.entries

    @staticmethod
    def enumerate_entries(j):
        return j.items() if type(j) is dict else enumerate(j)

    def entry(self, k):
        item = self.item
        if item.is_any():   # if List[Any], there is only one item descriptor for all keys
            return item

        if k not in self.entries:
            raise KeyError
        return self.entries[k]

    def inner_item(self) -> Descriptor:
        item = self.item
        # if type(item) is MappingDescriptor and (not item.is_uniform() or ): # TODO
        #     return item
        if type(item) is PrimitiveDescriptor or not item.is_uniform(): # TODO
            return self
        else:
            return item.inner_item()
        # if type(item) is MappingDescriptor and item.is_dict(): # TODO
        #     return item
        # elif item.is_uniform():
        #     return item.inner_item()
        # else:
        #     return item

########################################################################################################################


class Discovery:

    def __init__(self, merge_array_items: bool = True) -> None:
        self.merge_array_items = merge_array_items
        super().__init__()

    def object_descriptor(self, j):
        if j is None:
            return PrimitiveDescriptor('null')
        elif type(j) is int:
            return PrimitiveDescriptor('int')
        elif type(j) is float:
            return PrimitiveDescriptor('float')
        elif type(j) is bool:
            return PrimitiveDescriptor('bool')
        elif type(j) is str:
            return PrimitiveDescriptor('str')
        elif isinstance(j, list):
            item_descriptors = {i: self.object_descriptor(v) for i, v in enumerate(j)}
            if len(item_descriptors) == 0:
                return MappingDescriptor({}, 'list', False, None)
            item_descriptors_list = list(item_descriptors.values())
            merged = Descriptor.merge(item_descriptors_list)
            is_uniform = not merged.is_any()

            if self.merge_array_items:
                if is_uniform:
                    # "" means "all/any of" items
                    descriptor = MappingDescriptor(
                        entries={
                            # 0: merged
                            0: MappingDescriptor(
                                entries=merged.entries,
                                kind=merged.kind,
                                uniform=item_descriptors_list[0].uniform,
                                length=merged.length,
                            )
                        },
                        kind='list',
                        uniform=True,
                        length=len(item_descriptors)
                    )

                    # import sys
                    # print('=================================================================', file=sys.stderr)
                    # for item, desc in item_descriptors.items():
                    #     print(item, desc, file=sys.stderr)
                    # print('-----------------------------------------------------------------', file=sys.stderr)
                    # print(descriptor, file=sys.stderr)
                    # print('=================================================================', file=sys.stderr)

                else:
                    descriptor = MappingDescriptor({i: merged for i, d in item_descriptors.items()}, 'list', is_uniform,
                                                   len(item_descriptors) if is_uniform else None)
            else:
                descriptor = MappingDescriptor({i: merged for i, d in item_descriptors.items()}, 'list', is_uniform,
                                               len(item_descriptors) if is_uniform else None)

            debug("object_descriptor", descriptor=descriptor)
            return descriptor
            # return self.array_or_list_descriptor(j)
        elif isinstance(j, dict):
            item_descriptors = {k: self.object_descriptor(v) for k, v in j.items()}
            if len(item_descriptors) == 0:
                return MappingDescriptor({}, 'dict', False, None)
            descriptors = list(item_descriptors.values())
            merged = Descriptor.merge(descriptors)

            # import sys
            # print('=================================================================', file=sys.stderr)
            # for item in descriptors:
            #     print(item, file=sys.stderr)
            # print('-----------------------------------------------------------------', file=sys.stderr)
            # print(merged, file=sys.stderr)
            # print('=================================================================', file=sys.stderr)

            is_uniform = not merged.is_any()
            # is_uniform = merged.is_uniform()
            if is_uniform:
                return MappingDescriptor(
                    {i: merged for i in item_descriptors},
                    'dict', is_uniform, len(item_descriptors) if is_uniform else None
                )
            else:
                return MappingDescriptor(
                    item_descriptors, 'dict', is_uniform, len(item_descriptors) if is_uniform else None
                )
            # return self.array_or_dict_descriptor(j)
        else:
            raise AssertionError()

########################################################################################################################


def compute_column_paths(descriptor: Descriptor) -> List[Tuple[str]]:
    result = []
    compute_column_paths0(descriptor, [], result)
    return result


def compute_column_paths0(descriptor: Descriptor, path: List[str], result: List[Tuple[str]]):
    if type (descriptor) is AnyDescriptor:
        raise ValueError(type (descriptor))
    for name, value_descriptor in descriptor.items().items():
        child_path = path + [name]
        if value_descriptor.is_dict() and value_descriptor.items():
            compute_column_paths0(value_descriptor, child_path, result)
        else:
            result.append(tuple(child_path))


def compute_row_paths(j, descriptor: MappingDescriptor) -> Tuple[List[Tuple[str]], Descriptor]:
    result = []
    row_descriptors = []
    compute_row_paths0(j, descriptor, [], result, row_descriptors)
    debug("compute_row_paths", result=result)
    return result, Descriptor.merge(row_descriptors)


def compute_row_paths0(j, descriptor: Descriptor, path: List[Hashable], result: List[Tuple[Hashable]], row_descriptors: List[Descriptor]):
    debug("compute_row_paths0", descriptor=type(descriptor))
    if type(descriptor.item) is PrimitiveDescriptor or not descriptor.item.is_uniform():
    # if type(descriptor) is PrimitiveDescriptor or not descriptor.is_uniform():
        debug("compute_row_paths0", path=path)
        result.append(tuple(path))
        row_descriptors.append(descriptor)
        return

    for key, value in descriptor.enumerate_entries(j):
        debug("compute_row_paths0", key=key, value=value)
        child_path = path + [key]
        # if descriptor.item.is_uniform() and descriptor.item.is_list():
        #     compute_row_paths0(value, descriptor.item, child_path, result)
        # else:
        #     result.append(tuple(child_path))
        compute_row_paths0(value, descriptor.item, child_path, result, row_descriptors)


def descriptor_by_path(d: Descriptor, path: Tuple[str]) -> Descriptor:
    for name in path:
        d = d.items()[name]
    return d


def child_by_path(value, path: Tuple[Hashable, ...]) -> Optional[Hashable]:
    """ returns ... if path is not applicable to value """
    for key in path:
        if value is None:
            return ...
        if isinstance(value, dict):
            if key in value:
                value = value.get(key)
            else:
                return ...
        elif isinstance(key, int):
            if 0 <= key < len(value):
                value = value[key]
        else:
            print('value', value)
            print('path', path)
            print(key)
            raise ValueError
    return value


if __name__ == "__main__":
    import sys
    import json
    from datatools.json.util import to_jsonisable
    json.dump(to_jsonisable(Discovery().object_descriptor(json.load(sys.stdin))), sys.stdout)
