"""What people in a film carry and do: the part of the stage that keeps a story believable.

    [item: mug, at counter, lift cup-lift, set down cup-down, sip cup-sip, holds coffee]
    [Mara: pick up mug]
    [Mara: give mug to Keeper]
    [Mara: fall asleep]

A Person remembers whether they are awake and what is in their hands. An Item remembers where it is, who has
it and what is in it. Company is the part of stage.World that changes them, and it refuses anything that can't
happen, such as drinking from a mug that is still across the room. Where people are stays in stage.py.
"""

import math
from dataclasses import dataclass, field, replace

from .errors import FilmError

ARM = 0.7               # how far someone can reach, in film distance
ARMS = 1.0              # how far two people can hand something to each other
DOOR_NEAR = 0.9         # nobody further than this from a door can have opened it
HANDS = 2
ITEM_SOUNDS = ("lift", "set down", "give", "sip", "pour")
DEED_SOUNDS = {"pick up": "lift", "put down": "set down", "give": "give", "drink": "sip", "finish": "sip",
               "fill": "pour", "empty": "pour"}


class StageError(FilmError):
    """A cue that can't be carried out. The message is for the writer of the script."""


@dataclass
class Item:
    name: str
    sounds: dict = field(default_factory=dict)      # "lift", "set down", "give", "sip" or "pour" -> the name of a sound
    options: object = None                          # how those sounds are played
    contents: str | None = None                     # what is in it; "" is empty, and None is not known
    where: object = None                            # the stage.Source it was left at
    holder: str | None = None


@dataclass
class Person:
    asleep: bool = False
    holding: list = field(default_factory=list)     # the keys of items
    heard_asleep: bool = False                      # whether talking in this sleep was already noted


@dataclass
class Act:
    """What a [Name: ...] line did, so it can be heard."""
    sound: str | None
    source: object
    options: object


def _key(name):
    return " ".join(name.lower().split())


class Company:
    """The people and items of a stage.World."""

    def __init__(self):
        self.people = {}        # character -> Person
        self.items = {}         # lower case name -> Item

    def person(self, name):
        return self.people.setdefault(_key(name), Person())

    # ---------- items

    def add_item(self, name, words, options):
        key = self._named(name, "item")
        if key in self.items:
            raise StageError(f"There is already an item called {name}.")
        kind = self.item(words["like"]) if "like" in words else None
        item = Item(self.spoken(key), dict(kind.sounds) if kind else {}, options, kind.contents if kind else None)
        if kind:
            item.options = kind.options.played_with(options)
        item.sounds.update({word: words[word] for word in ITEM_SOUNDS if word in words})
        item.contents = words.get("holds", item.contents)
        if "with" in words:
            item.holder = _key(words["with"])
            self.person(item.holder).holding.append(key)
        elif "at" in words:
            item.where = self._find_near(words["at"])
            if item.where.character:
                raise StageError(f"To start with {name} in someone's hands, write  [item: {name}, with {words['at']}]")
        else:
            raise StageError(f"Say where {name} is, such as  [item: {name}, at table]  or  [item: {name}, with Mara]")
        self.items[key] = item

    def item(self, name):
        key = _key(name)
        if key not in self.items:
            raise self._unknown(name, self.items, "an item")
        return self.items[key]

    def _find_near(self, name):
        """Like find, but looking first in the place that is being described."""
        here, self.here = self.here, self.defining or self.here
        try:
            return self.find(name)
        finally:
            self.here = here

    def item_source(self, item):
        if not item.holder:
            return replace(item.where)
        if item.holder not in self.tracks:
            raise StageError(f"{self.spoken(item.holder)} has {item.name}, but isn't anywhere yet. Put them somewhere first.")
        return self._source(character=item.holder)

    # ---------- whether something can be done

    def _awake(self, key):
        if self.person(key).asleep:
            name = self.spoken(key)
            raise StageError(f"{name} is asleep, so they can't do this. Wake them first, with  [{name}: wake up]")

    def _gap(self, key, source, name=""):
        """How far someone ends up from a source, up to its nearest edge, or None if it is in another room."""
        here = self.place_of(key)
        x, y = self.tracks[key][-1][1:]
        if source.character:
            other, point = self.place_of(source.character), self.tracks[source.character][-1][1:]
        else:
            other, point = source.place, source.position
        if other != here and _key(name) not in self.doors:
            return None
        for thing in self._things(other) if not source.character and other else ():
            if _key(thing.name) == _key(name):
                u, v = thing.local(x, y)
                return math.hypot(max(0.0, abs(u) - thing.width / 2), max(0.0, abs(v) - thing.depth / 2))
        return math.dist((x, y), point)

    def _reach(self, key, source, name, limit=ARM):
        far = self._gap(key, source, name)
        if far is None or far > limit:
            who, what = self.spoken(key), self.spoken(_key(name))
            why = f"is in {self.places[self.place_of(key)].name}, which is another room" if far is None else "is too far away to reach"
            raise StageError(f"{what} can't be reached. {who} {why}. Walk them there first, such as  [{who}: walk to {what}]")

    def _holding(self, key, item):
        if item.holder != key:
            who = self.spoken(key)
            why = f"{self.spoken(item.holder)} has it." if item.holder else \
                f"It hasn't been picked up. Write  [{who}: pick up {item.name}]  first."
            raise StageError(f"{who} isn't holding {item.name}. {why}")

    # ---------- doing things

    def act(self, character, words, t):
        """Carry out [Name: ...]. Returns an Act. Raises StageError if it couldn't really happen."""
        key = self._someone(character)
        verb, what, who = words["verb"], words.get("what", ""), self.spoken(key)
        person, mine = self.person(key), self._source(character=key)
        if verb == "wake":
            if not person.asleep:
                raise StageError(f"{who} isn't asleep.")
            person.asleep = person.heard_asleep = False
            return Act(words.get("sound"), mine, None)
        self._awake(key)
        if verb == "sleep":
            person.asleep, person.heard_asleep = True, False
            if person.holding:
                self.notes.append((t, f"{who} falls asleep still holding {self._list(person.holding)}."))
            if self.poses[key][-1][1] == "standing":
                self.notes.append((t, f"{who} falls asleep standing up. Sit or lie them down first, such as  [{who}: lie down]"))
            return Act(words.get("sound"), mine, None)
        if verb == "use":
            source = self.find(what)
            self._reach(key, source, what)
            return Act(words.get("sound"), source, None)

        item = self.item(what)
        sound = words.get("sound") or item.sounds.get(DEED_SOUNDS[verb])
        if verb == "pick up":
            if item.holder:
                holder = self.spoken(item.holder)
                raise StageError(f"{who} already has {item.name}." if item.holder == key else
                                 f"{holder} has {item.name}. Write  [{holder}: give {item.name} to {who}]  instead.")
            source = self.item_source(item)
            self._reach(key, source, item.name)
            self._hold(key, item, t)
            return Act(sound, source, item.options)
        if verb == "fill":
            source = self.item_source(item)
            if item.holder != key:
                self._reach(key, source, item.name, ARMS if item.holder else ARM)
            item.contents = words["with"]
            return Act(sound, source, item.options)
        self._holding(key, item)
        if verb == "put down":
            if "to" in words:
                spot = self.find(words["to"])
                if spot.character:
                    raise StageError(f"To hand it over, write  [{who}: give {item.name} to {self.spoken(spot.character)}]")
                self._reach(key, spot, words["to"])
            else:
                spot = self._source(position=self.tracks[key][-1][1:], place=self.place_of(key))
            self._let_go(item)
            item.where = spot
            return Act(sound, replace(spot), item.options)
        if verb == "give":
            other = self._someone(words["to"])
            if other == key:
                raise StageError(f"{who} already has {item.name}.")
            self._awake(other)
            self._reach(key, self._source(character=other), self.spoken(other), ARMS)
            self._let_go(item)
            self._hold(other, item, t)
            return Act(sound, mine, item.options)
        if verb in ("drink", "finish") and item.contents == "":
            raise StageError(f"{item.name} is empty, so {who} can't drink from it. Fill it first, such as  "
                             f"[{who}: fill {item.name} with water]")
        if verb in ("finish", "empty"):
            item.contents = ""
        return Act(sound, mine, item.options)

    def _hold(self, key, item, t):
        item.holder, item.where = key, None
        held = self.person(key).holding
        held.append(_key(item.name))
        if len(held) > HANDS:
            self.notes.append((t, f"{self.spoken(key)} is carrying {len(held)} things at once: {self._list(held)}."))

    def _let_go(self, item):
        self.person(item.holder).holding.remove(_key(item.name))
        item.holder = None

    def _list(self, keys):
        names = [self.items[k].name for k in keys]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

    # ---------- noticing things that are odd, but possible

    def speaks(self, character, t, dreaming=False):
        person = self.people.get(_key(character))
        if person and person.asleep and not dreaming and not person.heard_asleep:
            person.heard_asleep = True
            who = self.spoken(_key(character))
            self.notes.append((t, f"{who} talks while asleep. That is fine for sleep talking. Otherwise wake them, with  "
                               f"[{who}: wake up]"))

    def uses_door(self, name, t, by=None):
        """Someone opens or closes a door. When nobody is named, anyone awake and near enough will do."""
        key = _key(name)
        if key not in self.doors:
            return      # set_door explains it
        door = self.doors[key]
        source = self._source(position=self.door_point(key), place=door.place)
        if by:
            who = self._someone(by)
            self._awake(who)
            self._reach(who, source, name)
        elif self.tracks and self.built(door.place) and not any(
                self.place_of(k) in (door.place, door.to) and not self.person(k).asleep
                and self._gap(k, source, name) <= DOOR_NEAR for k in self.tracks):
            self.notes.append((t, f"{door.name} opens or closes, but nobody is near it."))

    # ---------- in words

    def carried(self, key):
        """What to add about someone in a description, such as ", asleep, holding mug"."""
        person = self.people.get(key)
        if not person:
            return ""
        return (", asleep" if person.asleep else "") + (f", holding {self._list(person.holding)}" if person.holding else "")

    def items_in(self, place):
        """Items left in a place, as [(name and contents, stage.Source)]."""
        return [(item.name + ("" if item.contents is None else f", with {item.contents} in it" if item.contents else ", empty"),
                 item.where) for item in self.items.values() if item.where and item.where.place == place]
