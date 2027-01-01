# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.2.80] - 2027-01-01

### Fixed

- Asking to do something at a stop before continuing could take you past that stop.
- When you level up, the guide no longer offers a one-time choice you already have.
- When you level up, you learn only the new cantrips your class grants at that level and keep every cantrip you already know.

## [1.2.79] - 2027-01-01

### Fixed

- A trip could stall when its travel time was mistaken for a second charge.
- Areas saved without an embedded map now show the rooms you have explored and the paths leading out of them.

## [1.2.78] - 2026-12-30

### Changed

- At character approval, the guide explains how two shared spell slots work and when a free casting is available.
- Phone play has larger reading text, direct Map access, a Party drawer and a portrait list of who is nearby.
- Dice tumble, collide and rebound with the throw. Roll results and controls are unchanged.

### Fixed

- The combat narrator and reviewer now use the same roster names to distinguish creatures with identical display names in the opening initiative order.

## [1.2.77] - 2026-12-30

### Changed

- When asking which way to go, the guide can suggest the first public stop toward your main quest.

### Fixed

- When the game asks where to go, its fallback list no longer suggests the current location.

## [1.2.76] - 2026-12-30

### Changed

- Character creation starts by asking what you would enjoy doing. The guide lists choices when you ask for them (#2651).
- If the storyteller's reply cannot be approved, the game may try your turn once more before asking you to send it again. This can add up to 30 seconds.
- New adventures from the default adventure maker can link a locked door to the ways of opening it, where the adventure's own checks confirm the link.

## [1.2.75] - 2026-12-29

### Changed

- Examining a declared locked door or failing to open it can reveal ways to try without giving away a key's location.
- The skeletal archer in Keep of Doom has a new portrait animation.

## [1.2.74] - 2026-12-29

### Changed

- Adventures can now specify items that a search reveals for later pickup.
- New adventures from the default adventure maker now mark safely hidden items, so searching the room finds them.

## [1.2.73] - 2026-12-28

### Changed

- The map now opens up as the party visits places: unexplored terrain stays under a slowly drifting fog on desktop and mobile.

### Fixed

- The adventure maker keeps a puzzle linked to its reward when it wrote the reward item's identifier with different capitals or a hyphen.
- When the reviewer flags a move for skipping your first step, both storyteller and reviewer get a reminder to follow your order on the retry (#2577).

## [1.2.72] - 2026-12-28

### Fixed

- When a companion helps you retry a skill check, the game now tells the storyteller and the effects updater who gets the extra die and who casts the spell.

## [1.2.71] - 2026-12-28

### Changed

- The game remembers when a declared door opens from either side and keeps existing travel routes available.
- The storyteller and reviewer now get the same reminder when a failed skill check can be tried again with help.

## [1.2.70] - 2026-12-28

### Changed

- Added and refreshed animated portraits for characters and creatures in The Thornwood Watch and Keep of Doom.
- Added engine support for a check explicitly bound to a declared door and method. Success opens both sides. The game does not yet emit this binding.

## [1.2.69] - 2026-12-27

### Fixed

- The reply checker now gets a reminder when the game already saved at the player's request on the previous turn.
- The fight planner now sees when a prepared spell still has a free feat use after the hero runs out of spell slots (#2577).

### Changed

- The adventure maker's build report also flags a puzzle item that can be lost and a needed item that has no way to be found, without changing the adventure (#2577).

## [1.2.68] - 2026-12-27

### Changed
- In generated adventures, the journal keeps quest directions visible while withholding details of unreached deeds and undiscovered items (#2577).
- The adventure maker's build report now lists the quest faults it finds without changing the adventure (#2577).

## [1.2.67] - 2026-12-27

### Fixed
- The storyteller and reviewer now get a reminder when a check has already cost you health, reducing the risk of taking the same damage twice (#2577).
- Quest directions now agree during reply review, and loading an earlier save clears later quest endings from the journal (#2577).
- The adventure maker's location index keeps its roads, and the story-first maker no longer guesses where a quest giver stands from story text (#2577).
### Changed
- The adventure maker's build report now lists the quest faults it finds without changing the adventure (#2577).

## [1.2.66] - 2026-12-27

### Changed
- In combat, the game now rolls separate damage dice when a companion spends a spell slot on a verified single-target saving throw spell against one opponent (#2577).

### Fixed
- In combat, the game asks you to confirm before your hero surrenders (#2577).
- Keep of Doom now counts reaching the hidden entrance and entering the keep separately, and treats the scout's echoes as local phenomena (#2577).
- The shrine in Keep of Doom teaches the clearing's ritual, and the journal gives local leads on the way through the keep (#2577).

## [1.2.65] - 2026-12-27

### Added
- When you gain experience, a notice shows your share and what earned it (#2577).

### Fixed
- For puzzles that say when they are solved, the storyteller and the reviewer are now told what counts, so just reading a diagram or examining the puzzle is much less often taken as solving it. A different way to get the same result still counts (#2577).
- In combat, a lingering effect can no longer make your next cast free when a levelled spell needs no concentration and lasts exactly one round (#2577).
- If the game rejects six plans for your turn in a fight, it stops asking and gives you your line back (#2577).

## [1.2.64] - 2026-12-27

### Fixed
- When you talk to a creature that cannot speak by its stat sheet, it is now less likely to answer you in words (#2577).
- In a fight, the storyteller's helper sometimes says that you have no spell slot left although your sheet shows one. When you then say the cast again, the helper is now told what your sheet shows, and is much more likely to let you cast. Until now it often repeated its mistake (#2577).
- In a fight, when you cast a spell and are asked a question instead, the game now adds behind the question that the spell is ready and that you have a spell slot left for it, if your sheet shows that (#2577).

## [1.2.63] - 2026-12-26

### Fixed
- When a companion or a foe makes an attack, the game now rolls for them wherever it knows the numbers for it, also where the storyteller's helper had asked you for those dice. Until now that plan was sent back, and the next one could land the attack without a roll (#2577).
- When the storyteller's helper simply states the damage of a companion's or a foe's attack spell, the game now rolls the spell itself wherever it knows the numbers for it, so the spell can miss. Until now the stated damage counted (#2577).

## [1.2.62] - 2026-12-26

### Fixed
- When you cast a spell that helps with one skill, such as Guidance, and choose an ability such as Strength, the game is now less likely to turn the spell down. Until now it could tell you that you must choose a skill, and the die was lost (#2577).

## [1.2.61] - 2026-12-26

### Fixed
- When somebody walks along with you and the story only tells that they watch something as you pass, the game is now less likely to take this for staying behind. Until now such a person could be left at the last place against the story, as happened in one evening of play (#2577).

## [1.2.60] - 2026-12-26

### Fixed
- When you rest or wait until morning, the game now goes on to the next morning, also when you lie down early in the day. Until now a full night could end at six in the evening, or your rest was turned down as too long (#2577).
- When the story tells that somebody comes along with you, they now come along, and when somebody who travels with you says that they stay, they stay. Until now such a person could now and then be left behind, or be taken along against their word. With a local model this works as before (#2577).
- Two files no longer stop Python 3.9, the oldest version the game supports, when they are loaded (#2577).

## [1.2.59] - 2026-12-25

### Fixed
- New adventures: when a side quest asks you to learn something and a foe lets you pass for the same thing, the quest now gets a way of its own, such as a check or a thing to find. Until now it could stay open although you had found what it asks for (#2577).
- When dice wait for you in a fight and you ask a question first, an answer that ends in a choice, such as "go on, or do something else?", now reaches you too, and the dice still wait. Until now it was lost, and you read the same request for dice again (#2577).
- When you say goodbye to somebody in the story, the game now goes on. Until now it could take "Goodbye for tonight" for a wish to stop playing, and close. When you ask to stop, it still does (#2577).
- The first scene of an adventure now speaks to you as "you" from its first words. Until now it could tell of your hero by name, as of somebody else, above all in a place without people (#2577).
- In a fight, a spell that you or a companion cast could now and then slip past the rules: a spell that was not on the sheet worked, no slot was spent, or an attack spell ended the turn with no roll. Such a spell is now treated like every other one. Scrolls, wands and features that give a spell still work (#2577).
- When a quest is done, your journal now tells it as done, with everything you did for it. Until now it could say under a ticked quest that something was still to do (#2577).
- Your journal no longer rewrites a quest that is over each time another quest changes. Its text stays as you read it (#2577).
- When somebody who comes along with you is away from their home, the game now finds them also when the storyteller or its reviewer names the wrong home for them. Until now such a person could stay behind, although they had said that they would come (#2577).
- Eight more attack spells are now rolled and paid for by the game, for you and for your companions: Arcane Sword, Chill Touch, Conjure Fey, Flame Blade, Produce Flame, Ray of Sickness, Shocking Grasp and Starry Wisp. Until now the storyteller had to do it, and such a spell was often turned down. When a companion's first blow with a lasting spell such as Spiritual Weapon misses, the spell now stays (#2577).

## [1.2.58] - 2026-12-25

### Fixed
- When the storyteller tells that somebody comes along with you and does not write it down, the game now sees it nearly always and has it put right before you leave. Until now that person could stay behind at the old place, although the story had them at your side (#2577).
- When you hand over the thing that a quest asks for, it now leaves your pack, also when the person who takes it is not in your party. Until now the quest closed and paid its XP, but often you still carried the thing (#2577).
- When an adventure has many open quests with several steps, the storyteller now hears of more of them at once (#2577).
- A spell that you cast to help with a roll, such as Guidance, now counts on that roll, also when the time of the scene passes before you throw the dice, when you ask a question first, or when you load the game in between. Until now it could be over before you had rolled (#2577).
- When a companion casts an attack spell such as Guiding Bolt, the game now rolls the attack and the damage and takes the spell slot. Until now the companion could end up only defending, and the spell did nothing (#2577).
- When a condition or a spell begins or ends while a roll waits for you, the roll card now asks for the dice that count. Until now your dice could be turned down, and the roll was lost (#2577).

## [1.2.57] - 2026-12-25

### Changed
- New adventures: the level written on an area is now one that a single hero can have there, by what the areas before it pay. Until now the areas were numbered 1, 2, 3, and "This may be too hard for you yet" came too early. Foes, checks and rewards stay as they are (#2577).
- New adventures: the way between two steps of the main story now goes by the place where somebody asks you for help, where the map allows it. Until now many of them lived at the end of a side way, and you could finish the adventure without hearing of their side quest (#2577).

### Fixed
- An enemy who becomes your friend or joins you now pays XP, the same as one you beat, once. Until now it did so only when the storyteller also wrote down that the enemy gave up (#2577).
- When a step of a quest is about a foe and you win its Animal Handling, Persuasion or Intimidation check, the game now notes that the foe has calmed down or given in, and you get the XP for it, once. It does so only when nobody else there could be meant (#2577).
- When enemies leave after a talk, it is now written down, and you get the experience for it. Until now they were sometimes gone in the story, still there for the game, and paid nothing (#2577).
- When you have done what a side quest asks and only the storyteller can say so, the game now checks for it, one open quest each turn, so that the quest closes in your journal and pays its XP, once. Until now it could stay open for good (#2577).
- The journal tells the truth about how a step ended: what you did is told as done even when an earlier step was still open, and it says what became of the enemy. Until now it could say that you went another way, or that you got past an enemy whom you had killed (#2577).
- When the storyteller writes the name of a check in other letters, such as "Animal Handling", the game now knows which check it is, and your dice count. Until now you could be asked for a roll that nobody then counted (#2577).
- When the game asks you for dice in a fight and you ask a question first, it now answers you and still waits for your dice. Until now the turn could be lost, or the roll was made up for you (#2577).
- When a roll still waits for you and the storyteller gives it advantage or disadvantage, that roll changes. Until now a second roll for the same attempt was opened beside it (#2577).
- When you have earned a new level, the storyteller's offer to advance now comes again if you could not see it, because you were travelling, a fight began or you were asked for dice. Until now it was counted all the same, and after three of them no more came (#2577).
- When an adventure is over and you take on the next job that somebody told you about, the game now makes that adventure. Until now the storyteller sometimes tried to travel to it, and you were told that the place cannot be reached yet (#2577).

## [1.2.56] - 2026-12-25

### Added
- An enemy whom the adventure gives no rating is now worth XP too, the same for a peace, a flight or a won fight, once (#2577).
- New adventures: when a step is about a foe, a truce with that foe can end the step, where the creator says so (#2577).

### Changed
- Every answer of the AI starts sooner: the game gets the next call ready while you read. It does so only while the computer has memory to spare (#2577).
- New adventures: in an area for levels 1 to 4, one puzzle pays at most 450 XP. Until now it could pay 1100, more than a new hero needs for two levels (#2577).

### Fixed
- When you ask the guide of a new game for another adventure, the game now changes to it. Until now the guide sometimes agreed and nothing happened (#2577).
- In a fight, a hero who still has a spell slot is now told far less often that none is left. Until now this happened often when they cast a healing spell on themself (#2577).
- When you type too few or too many numbers for a roll of several dice in a fight, the game asks you again. Until now the turn could stop there (#2577).
- When a quest asks you to give away a thing that you do not have, the journal and the storyteller now lead you to the place where it lies. New adventures: the main story itself finds every thing that one of its steps gives away, so nobody has to do a side quest to reach the end (#2577).
- New adventures: when a check needs a certain thing, the storyteller knows it and tells you what is missing before you roll (#2577).
- You can hand a thing to anybody who is with you, not only to somebody of your party: the bell to the one who lost it, the letter to its owner. The rules engine takes it off your sheet, and the quest counts it as handed over. The storyteller's reviewer accepts both ways in which such a gift can be written down. Until now it often had to try again (#2577).
- The storyteller's reviewer no longer asks for a report on a quest step that the game records by itself, and no longer believes that you still have a thing of the adventure that you gave away or used up (#2577).

## [1.2.55] - 2026-12-25

### Added
- Companions in a fight know their own spells and slots, so they no longer deny a spell that they have ready (#2577).

### Fixed
- Guidance, Bless, Pass without Trace and other effects that help a check now count on every kind of roll they are made for. The check line names a flat number with its source. Until now a Guidance cast for a Strength check, for example, was never rolled (#2577).
- In a fight, a hero, companion or enemy casts only spells that are on their own sheet, a levelled spell always costs its slot, and a spell that lasts is never paid twice. A companion's spell attack that was declared without a result is now rolled instead of hitting nobody (#2577).
- An adventure that you had made is no longer thrown away when its last content check gives no answer. It is kept, and the next start of the game asks again. The toolkit page says: "X is finished. It opens the next time you start or load the game." (#2577).
- Several adventures that wait for the next start can no longer block each other because their places use the same codes, and texts inside an adventure keep pointing to the right places when the codes change (#2577).
- New adventures: the plot of each area knows what the other areas have told, the last main step really ends the story, a side quest belongs to the places where its deeds are, and overcoming an enemy or solving the puzzle that belongs to it counts as one and the same deed (#2577).
- New adventures no longer use the name of somebody in your party for a new person (#2577).

## [1.2.54] - 2026-12-24

### Added
- Every new adventure from the module creator gets the full quest build: each main step says how it can end, things that belong to a quest are placed where you can find them, a quest with several parts is counted part by part, and the finished adventure is checked for things and tasks nobody could reach (#2577).
- The game keeps a book of the things that matter to a quest: who has them, where they lie, and whether they were handed over (#2577).
- Enemies that you drive off or send away pay their full experience once, shared equally, as after talking them out of a fight or winning it. If you only hide until they have gone, they pay nothing; beating them later still pays in full (#2577).
- Once in a fight the dice card reminds a Paladin after a hit: "Divine Smite can still join this hit: say "I cast Divine Smite" before you roll the damage." (#2577).

### Fixed
- Whoever is healed from 0 hit points in a fight wakes, whatever healed them, and acts again. Until now only a potion did that; after a healing spell a hero could stay "unconscious" until the fight was lost. A hero left like that in an older save wakes when you load it or after a long rest (#2577).
- A Rage, a breath weapon or another feature named in the line that starts a fight no longer costs you the turn, and it is paid once (#2577).
- Shouting enemies off no longer runs into "I lost my place" lines because two rules of the game disagreed about how they left (#2577).
- The main story of an adventure made by the module creator could stop for good at beasts that you had already got past, or at a friendly person whom you had left. When you have been where they are and go on to the place of the next step, the story now goes with you, also over ground you know. They stay where you left them. Other people and the great enemy of a story still have to be dealt with (#2577).
- In adventures made by the module creator somebody could be told as standing in a room, not be shown when you arrived there, and join you as a second person of the same name while the first one stayed at home. The person whom the story needs in a room is now there when you come in, and it is the same one (#2577).
- An adventure from the builder page for which you name no level is now made for the level of your party, or for level 1 without a party. Until now it was made for levels 3 to 5, too hard for a new hero. The page says beside the wish for which levels it will be made; name another level in your wish if you want one (#2577).
- Fights are told the way you described your move: what you call out and how you go in can be in the scene (#2577).
- A spell you cast right before a fight is no longer lost or paid twice, also when it is laid on a friend (#2577).
- When the connection drops while you make your hero or in the first half hour, your line stays in the box, also after you reload the page, and the game says what it is doing (#2577).
- The same refused step is no longer tried again and again behind the scenes while you wait (#2577).
- When a room of an older save has lost its files, its enemies are still counted when you beat them (#2577).
- Smaller things: the time of your last visit to a place is right, a hit and a miss are told as the dice fell, and the saving throws on the sheet are the ones the game uses (#2577).

## [1.2.53] - 2026-12-24

### Added
- Quests with several parts. The journal shows each part with its own box ("1 of 3 done"), and the game itself closes a part when it has seen the deed, in whatever way you did it. The three bells and the last step of The Thornwood Watch use it first (#2625).
- When a main step ends, a small line under the story says so and names what is next and where (#2625).
- Paladins can use Divine Smite. After a melee hit, say that you cast it before you roll the damage; the game knows the free use and the spell slots (#2625).
- "This may be too hard for you yet." stands under the story when you first enter a harder area. When your next main step is too hard, people name places you have seen the way to and never been to, and the journal lists them (#2625).

### Fixed
- In adventures made by the module creator the main story could stop for good at a step that only wants you to go somewhere. Such steps now end by themselves, and the journal always shows the next one with its place. A step with a beast in it still waits until that beast is dealt with (#2625).
- Fewer lost turns on the road. A stop on the way keeps your goal, "I go on" goes on, and leaving with somebody who joins you works. When the review misses something in a trip, it now reads what the storyteller really wrote (#2625).
- A beaten enemy can be spared, freed or finished after the fight, and the experience is paid once (#2625).
- When enemies agree to leave, searching the place in the same breath no longer keeps the game from counting them as gone and giving you the experience (#2625).
- A companion uses the healing potion in a fallen hero's pack when it is the one at hand, and can still act (#2625).
- When you aim at an enemy who is already down or gone, the game asks whom you mean before any die is rolled (#2625).
- A spell, breath or flame of the right kind works on a thing in a room when the place says so (#2625).
- Two different things taken, or two potions given and drunk, in one turn both count (#2625).
- What people tell you late, or right after a fight, stays in your journal (#2625).
- The main lead no longer vanishes when you leave the place of a step before it has begun (#2625).
- On a phone the line you have sent stays on the screen until the answer comes, and the newest words stay in view above the keyboard (#2625).

## [1.2.52] - 2026-12-23

### Fixed
- The journal always tells your quests in your own story's words. In 1.2.51 it could show the adventure's notes, with the solutions, while your hero stood at the place of the next main step. The same could happen for a moment while a quest was being updated (#2623).
- When the text of a quest cannot be written, the journal keeps the one you already know (#2623).
- A new game begins with an empty journal; the one of an earlier game in the same adventure no longer shows through (#2623).

## [1.2.51] - 2026-12-23

### Fixed
- Adventures the game creates can be finished again. In 1.2.50 the main quest of a created adventure stopped after its first steps, because a step nobody had closed held up all the later ones. Now the story goes on when your hero does what the next step asks, and the step before is closed behind you. An enemy who still stands in the way is not skipped. Games already begun go on from where they are (#2621).
- The journal offers the next step of the main quest when you stand at its place, also while the one before is still open (#2621).

## [1.2.50] - 2026-12-23

### Added
- While you make your hero, the game itself lists the options of a question. Before, the guide sometimes asked and left them out (#2619).
- Rage does what the rules say: you resist blows, cuts and stabs, your Strength attacks hit harder, and Strength checks and saves get advantage. The page tells you when your Rage begins and ends (#2619).
- Ten traps in The Thornwood Watch and Keep of Doom now have their saving throw and damage in the rules engine. This reaches games already begun (#2619).
- A single enemy or person who stands here can make a check or a saving throw with their own numbers, for example Sir Garran (#2619).

### Changed
- In adventures the game creates, a quest no longer completes itself when you walk into one of its rooms. You have to do what it asks (#2619).
- What you won with a check stays won. When you come back later, the storyteller does not ask for the same roll again (#2619).
- In Keep of Doom, both side quests of the Hollow show in your journal from the start (#2619).
- At the end of a level-up, the guide tells you in plain sentences what your hero gained (#2619).

### Fixed
- When your OpenAI project reaches its spending limit, the game says so. Before, it told you to try again (#2619).
- When OpenAI refuses or does not answer in a fight, the fight stays open and your words go back into the box, so you can send them again. This also works in a fight from an older save (#2619).
- When OpenAI is silent at the start of a game, the page tells you within seconds and lets you go on after about half a minute, not after nine minutes (#2619).
- When a picture cannot be made, the game says why, and the button stays usable (#2619).
- A hit stays a hit when you ask a question or name Divine Smite before you roll the damage (#2619).
- Fewer turns are lost: the storyteller's replies are no longer sent back for a missing "are you ready to go?", for a harmless note in the quest log, for five minutes of talk, for a farewell to somebody who is not in your party, or for something the game had already written down (#2619).
- "You choose the rest" while making a hero always brings an answer, also when a pick opens new picks (#2619).
- The storyteller sees the spells you prepared at a level-up (#2619).
- When somebody peaceful leaves at the end of a quest, the quest closes. In Keep of Doom, the quest around Morvath's worry for Elen can be completed by telling him openly (#2619).
- Older saved games get the improved room texts and quest leads too (#2619).

## [1.2.49] - 2026-12-23

### Added
- When an adventure is made for heroes of a higher level than a new hero, the guide says so in the list and again when you pick it (#2612).
- You can still change the adventure while you are making your hero. What you have chosen for the hero stays. Before, the guide could agree to a change and the game began in the old adventure (#2612).

### Changed
- Before your hero's first turn in a fight, only one enemy attacks your hero. The others turn to somebody else or hold back (#2613).
- When you wait for an answer or for somebody who was sent for, the next reply brings it (#2612).
- In The Thornwood Watch, the game knows who stands at the bandits' gate, Maelo has one flask of clean water left for the Withered Hart, and you find Ranger Thane alive and awake. The last two apply to new games (#2612).

### Fixed
- The game no longer stops when you leave a place and the written summary holds a broken character. This could happen in the Forgotten Ossuary, right before the end of Keep of Doom (#2609).
- Keep of Doom no longer gets stuck at its end after you bind the relic with the ritual: Sir Garran is himself again, the cage falls apart and Elen is free. New games have the whole of it; in a game already begun, the room shows her free once Garran's fate is settled (#2616).
- After you solve a puzzle, the storyteller no longer mixes up which puzzle it was when another step has to wait for the next turn (#2617).
- Eldritch Blast, Poison Spray and other attack spells no longer do nothing in a fight. You roll for them as for a weapon (#2613).
- Hex and Hunter's Mark work as a bonus action beside your attack, in the same turn, at every level (#2613, #2615).
- Companions who travel with you no longer stay behind when a trip stops on the way (#2611).
- A trip keeps its goal, and the game no longer says that you set off when you did not (#2611).
- After a level-up, hit dice, armor class and always-prepared spells such as Divine Smite and Find Steed are right at once (#2610).

## [1.2.48] - 2026-12-22

### Changed
- On a longer trip through places your party already knows, you go on to where you wanted to go instead of stopping halfway. A stop you ask for, enemies, and places you have never seen still stop you (#2606).
- In The Thornwood Watch, freeing Sylara is now a side quest and gives its experience once. This applies to new games (#2606).
- In The Thornwood Watch, Sila tells you what was stolen from her, and her chest is named when you find the raiders' cache. A failed search for the bell clapper can be continued for an hour instead of ending there. This applies to new games (#2606).

### Fixed
- Leveling up no longer adds spells you did not choose, unless you leave the choice to the guide. If spells are still open, the guide asks you before anything is written to your sheet (#2606).
- Spells that your class, species or a feat always gives you no longer use up your choices when you level up (#2606).
- When the story says that someone joined you although they did not, they no longer vanish from their place (#2606).

## [1.2.47] - 2026-12-22

### Changed
- In The Thornwood Watch, healing the Withered Hart finishes its quest and gives its experience, and the Hart leads you on. This applies to new games (#2604).
- In The Thornwood Watch, you see who is waiting for you when you reach the last place, and Sylara when you enter her grove, before anything happens. This applies to new games (#2604).
- Adventure creators can mark a place where enemies stand in plain sight on arrival (#2604).

### Fixed
- Something you found with a successful check is no longer taken back a turn later (#2604).
- Setting off no longer fails because the story also wrote a quest note that was already recorded (#2604).
- The hint to talk to Trader Sila stays until you have her quest, instead of ending with your first visit (#2604).

## [1.2.46] - 2026-12-22

### Added
- Finishing a side quest now gives experience, once per quest. Adventure creators can set how much it is worth (#2602).
- Making a lasting peace with a hostile group gives experience, as winning the fight would. Being let through once does not (#2602).
- When you look for a way on, your companions and the storyteller name the real ways from where you are, how long they take, and whether the next place may be too hard for you yet. Secret ways stay secret (#2602).
- Ask what to do next, and someone with you or the story itself tells you the open leads and the first stop on the road (#2602).

### Changed
- In The Thornwood Watch, Sila's chest can still be found when the first search fails: the party can keep searching for an hour. This applies to new games (#2602).
- In The Thornwood Watch, the bandits on the trail no longer wait in ambush once the bells ring again. This applies to new games (#2602).

### Fixed
- Talking a whole group down settles everyone the group's leader speaks for, and pays for it once (#2602).
- Coins and items agreed in a peace change hands together with the peace, or not at all (#2602).
- A helper who says goodbye goes home, even when the same reply also moves the party or settles someone who is there (#2602).
- A quest is no longer marked complete only because the player says it is done (#2602).

### Note for saved games
- Side quests you finished before this version stay finished and give no experience afterwards (#2602).

## [1.2.45] - 2026-12-22

### Added
- The desktop journal opens with a Leads note: what to do next, where, and the road there. It warns when a place may be too hard for you yet. The Thornwood Watch and Keep of Doom have their own hints, and adventure creators can write them for new adventures (#2600).

### Changed
- The desktop game screen has the tavern look of the mobile game, and keeps combat in the story (#2596).

### Fixed
- A fight you have just won no longer starts again by itself (#2598).
- Giving a healing potion to a fallen ally in combat heals them right away, without asking how it is handed over (#2599).
- Finishing a main quest no longer crosses out its open side quests in the journal (#2600).

## [1.2.44] - 2026-12-22

### Fixed
- Resting, potions and revival work when a party member is down: a conscious member can spend their own Hit Dice on a short rest, a healing potion given to a downed ally in combat heals them, and a heal from 0 HP no longer fails on an undeclared condition (#2592).
- The player is told when a helper's task ends and they leave the party, and the story stops describing them as still present (#2593).
- Side quests close when their authored requirements are met: the storyteller and its review now see the quest's authored outcome, so repaired places are described as repaired (#2594).

## [1.2.43] - 2026-12-22

### Fixed
- An enemy's saving throw is no longer asked of the player; the game rolls it (#2586).
- A melee attack now shows the attacker closing to striking distance, so a hit on someone who stayed back makes sense (#2588).
- After loading a save, the welcome-back text no longer carries on a fight that had already ended (#2589).
- Places you repaired are described as repaired once their quest is complete. In The Thornwood Watch, the bells are no longer called silent after you restore them (#2590).

### Added
- Adventure creators can write an "after the quest" description for a place; new adventures built with the creator get them automatically (#2590).

## [1.2.42] - 2026-12-21

### Changed
- On a short rest, each hurt companion now uses one of their own Hit Dice automatically. Your own Hit Dice stay your choice (#2580).
- The rest summary shows the health of anyone still wounded instead of "nothing to recover" (#2579), and tells you when someone is out of Hit Dice and needs a long rest (#2583).
- In a fight you are told when your ammunition is nearly gone, for example "Mira: Arrows left: 1." (#2581).
- The Shadow Corrupted Wolves in The Thornwood Watch bite for less damage. Games that already met them keep the old numbers (#2575).

### Fixed
- Every check roll in a fight now shows a roll card (#2576).
- "Take something, then travel" no longer loses the action: the first step happens and the game asks if you are ready to go (#2578).
- A second pending roll no longer stalls the turn (#2578).
- No stray "say that again" line after a result that is already saved (#2578).
- A companion who falls in a fight you retreat from stays with the party instead of being described as left behind (#2583).
- Mobile and desktop story replies keep actions in the narration and show each speaker's quoted lines separately (#2582).

## [1.2.41] - 2026-12-20

### Changed
- Roll cards for a check in a fight now name the check, for example "Strength (Athletics)", and you are asked to choose when more than one check fits (#2573).

### Fixed
- Attacking with something that is not a weapon on your sheet no longer stalls the turn: after one correction the game asks you what you want to do (#2571).
- NPC dialogue is formatted the same way on desktop and mobile (#2572).

## [1.2.40] - 2026-12-20

### Added
- Rogues now deal Sneak Attack damage: on a hit with a finesse or ranged weapon made with advantage, the extra dice are added automatically once per turn and shown on the damage roll and in the result line (#2568).

### Fixed
- Weapon damage always comes from the dice that were rolled, including on critical hits; a hit can no longer deal more or less than its dice show (#2568).
- A turn that does one thing and then travels (search the body, then follow the trail) no longer ends in the "dice rolled off the table" line; the storyteller resolves the first step with the character you chose and asks before moving on (#2569).
- A failed search no longer reads as proof that nothing is there, and spotting a trail no longer moves the party along it (#2569).
- When a long journey stops at a place on the way, the arrival says so plainly and no longer suggests an item was left behind (#2569).

## [1.2.39] - 2026-12-19

### Fixed
- The side panel, the welcome-back message and arrival narration now agree on who is nearby; someone present is no longer left out of the welcome-back, and a bystander who shares a companion's name no longer shows that companion's health (#2566).

## [1.2.38] - 2026-12-19

### Fixed
- Searching for something ordinary the adventure does not describe gets a plain answer instead of stalling the turn (#2562).
- The welcome-back message mentions who else is at your location (#2564).

## [1.2.37] - 2026-12-19

### Fixed
- Making a new hero also works on a Windows download, where some shipped files have Windows line endings (#2557).
- A player who left during character creation sees Continue and resumes the unfinished hero (#2493).
- Buying or looting an item you already hold adds to it, and an old save with a used-up and a new copy of an item can use it (#2556, #2559).
- On phones, unread narration keeps its space and the old Story text default is migrated (#2555).

## [1.2.36] - 2026-12-19

### Fixed
- Making a new hero, starting fresh, opening a second hero and resetting a module work again; they failed since 1.2.32 (#2552).
- A used-up item no longer stays in the inventory, and buying, looting or being given more of it works (#2551).
- The "Finishing your turn" notice also shows while the character sheet updates after a reply (#2550).

## [1.2.35] - 2026-12-19

### Fixed
- When a trip is cut short, the Dungeon Master still mentions the step you left for your next turn (#2548).

## [1.2.34] - 2026-12-19

### Added
- Greater, Superior and Supreme healing potions (#2545).
- The Dungeon Master can give a healing item it invents its own healing dice, within the rules; the game rolls them and remembers them for that item (#2545).

### Fixed
- Every healing item now heals through the game outside a fight, including items from an adventure (#2545).
- After the reply is shown, background work reads "Finishing your turn" instead of "The Dungeon Master is answering" (#2546).
- The welcome-back message names who is nearby instead of saying no one is there (#2546).

## [1.2.33] - 2026-12-18

### Fixed
- A healing potion now works outside a fight: the game rolls it, applies the healing and removes the potion, and the Dungeon Master tells you the amount (#2542, #2543).
- Healing potions from a starting kit or an older save now work in a fight too (#2542).

## [1.2.32] - 2026-12-18

- A move takes its own turn. The Dungeon Master narrates the arrival and leaves further actions for your next decision.
- If the game cannot finish checking a reply, it now tells you whether to try again or keep playing (#735).
- The reminder about your first action in a fight now disappears when you answer it (#882).
- Clearing the input box now dismisses the notice about a returned line (#1732).
- A dice draft that was already used can no longer be sent against a later roll (#2535).
- Clearer waiting and failure messages: one "Trying again" notice, and a plain line when a turn did not go through (#2536).
- Plainer wording across notices and screens; the adventure-check notice shows once per adventure (#2538).

## [1.2.31] - 2026-12-17

- The phone story log no longer announces a return to play after the whole party falls (#1403).
- In a fight, an attack or damage roll you owe now shows a roll card with a Roll for me button, for weapons and spells (#2530, #2531).

## [1.2.30] - 2026-12-17

- Travel narration and the game clock now use the same time for each leg of a journey (#2518).
- The character creation guide can see which open choices it asked about last turn (#2519).
- New heroes wear their starting armor and shield by default when their training and Strength allow it (#2522).
- A hero keeps their class armor on after a change of background during creation (#2523).
- Tidier header, character sheet and phone layout (#2520, #2524).

## [1.2.29] - 2026-12-16

- Fixes 1.2.28, where the storyteller could not answer and every turn reported that the AI service was unreachable (#2514).

## [1.2.28] - 2026-12-16

- You can start a new hero without losing the one you have: use "New hero" in the menu, and "Heroes" to go back to an earlier one. Your settings and key carry over (#2511).
- The phone layout fits the dice controls and makes the story, chronicle, health and spells easier to reach (#2510).
- Internal progress lines and the "new adventure added" notice no longer appear in the middle of your story (#2507, #2508).
- A Load interrupted at the wrong moment can be retried by loading again (#2505).

## [1.2.27] - 2026-12-15

- On a slow connection the character sheet, inventory, map, party and location now load instead of staying on "Loading...", a waiting dice roll comes back after a reload, and a line the game received is no longer reported as not sent (#2503).

## [1.2.26] - 2026-12-14

- After you answer a roll, the game no longer treats your answer as a new attempt, which could loop and lose your turn (#2487).

## [1.2.25] - 2026-12-14

- The launcher checks the web player before asking you to open it (#2491).
- Save and connection test errors give a next step without showing technical details (#2491).
- A repeated setup answer no longer answers the next question (#2491).
- Setup suggests a restart if manual recovery is unavailable (#2491).
- Correcting your key during setup resumes the adventure without asking you to restart (#2491).
- During a turn, when OpenAI or Claude goes quiet, the game now waits at least 10 seconds before it asks again (it could ask again after 3 seconds), so a slow answer is no longer cut off and asked for a second time. Character setup and level-up keep their own waits (#1981).
- When the AI has to be asked again during a turn, the first time is no longer announced. From the second time in the same turn the player sees one card for the whole turn, not one card per try, and "Connection to OpenAI restored. Continuing." appears at most once, and only after that card. The tries are counted on the wait line. Errors, such as a failed connection, still show their own line, and character setup and level-up show their cards as before (#1981).
- When the AI goes quiet during a turn and is asked again, the card now reads "OpenAI is responding slowly right now. Still working on your turn. Your turn is safe." (with the provider's own name), in place of "Connection problem: OpenAI didn't respond within ... s". A slow provider is not a lost connection. "Couldn't reach OpenAI" and the final "isn't responding right now" notice are unchanged (#1981).

## [1.2.24] - 2026-12-13

- Character creation is quicker for a new player: the guide offers to build the whole hero from your idea, gives each option with what it means, writes out a list in full when you ask for it, asks three or four related things at a time, and proposes a pick when a question stays unsettled (#2478).
- After a change the guide tells only what changed, and the first telling is always the whole sheet (#2478).
- Personality, ideal, bond and flaw are offered as suggestions you can change, and the guide no longer says a species gives a language (#2478).
- A cantrip your species already gives is no longer offered as a pick, and the guide is told when a pick was not taken (#2478).
- Headless mode reports a quit that lands at the end of a turn as a player exit (#2478).

## [1.2.23] - 2026-12-13

- With Gemini as the provider, the tasks that used Gemini model names Google has retired now use their current models: gemini-3.1-flash-lite in place of gemini-3.1-flash-lite-preview, and gemini-3-flash-preview in place of gemini-3.1-flash-preview. Their settings are unchanged (#2467).
- With Gemini as the provider, the session cost line now shows an estimate in dollars at Google's list prices, counting Gemini's thinking tokens and cached input as Google bills them. It shows dollars only while every call in the session could be priced; otherwise it shows the number of calls, as before.
- With Claude as the provider, a message with no text is no longer sent as an empty block (which Claude refuses), and an answer cut off at the context limit is treated as incomplete, like one cut off at the length limit (#1289).
- Claude can now be chosen as the AI provider in Settings, with its own API key. Each task uses Claude Haiku 5.5, or Claude Sonnet 5.5 where the game uses a stronger OpenAI model, and the session cost line prices it. It is never chosen for you, and a hosted world does not offer it (#1289).
- When the game looks up which memories a companion recalls for something the player says, the request now lists the memories before the player's line, so the start of the request stays the same from turn to turn (#2459).
- On a travel turn, the travel facts given to the AI that reviews the Dungeon Master's reply now come after the history instead of near the top, so the unchanged start of the review request can be reused from turn to turn (#2459).
- The spell notes the Dungeon Master gets with a spellcaster's sheet are now written the same way on every turn, so the AI service can reuse more of the previous request (#2459).
- In combat, when the AI names the player's unarmed strike (or another attack on the sheet) only by its name, it is now asked to point at the sheet's attack row and try again, so the strike is resolved from the sheet: an unarmed strike deals its flat damage and the target's resistance applies, instead of the AI's own damage die (#2386).
- When the game's save files stay busy, a combat round no longer waits for them without end. A combat step that cannot save within 5 seconds pauses the turn with the usual line, so the action can be tried again; an enemy's or companion's turn that keeps meeting busy files asks for "go on" on the third try. A Load waits at most 5 seconds for a fight to let go of the files, and a Dungeon Master reply that cannot reach them within 5 seconds ends with the usual line that the action could not be completed (#1981).
- An adventure can now list a special weapon that keeps its bonus when it is picked up and used. In Keep of Doom, the masterwork longsword in the Fallen Barracks (+1 to attack rolls) and the guard captain's enchanted crossbow at the Guard Post (+1 to hit and damage) are now listed items (#2394).
- In a saved Keep of Doom game, a find that is already a listed item is no longer named again in the room's loot text after the party leaves and comes back (#2394).
- When an adventure is built, its letters, journals, maps, jewelry, other valuables and magic finds are now listed items the party can pick up as themselves, as keys and quest items already were; coins, standard gear from the core rules (such as a potion of healing or a spyglass), and weapons, armor and ammunition stay in the room's loot (#2394).
- A find that a new adventure names exactly as an item from the core rules, such as a Ring of Evasion or a potion of healing, now stays in the room's loot instead of becoming the adventure's own item (#2394).
- Pressing Cancel in the module toolkit as a build finishes now stops it before the adventure is added; a Cancel that comes after the adventure was added no longer reports it as cancelled (#204).
- A new place being built during play is no longer added to the game folder after another copy of the game on that folder loaded or reset it, or started its own new place; the build ends as any failed build does (#204).
- When a second pick-up or hand-over is refused in the same turn, the turn now ends at once, with the plain line saying why when there is one, instead of asking the Dungeon Master again and again (#2394).
- When a pick-up or a hand-over still cannot happen after the Dungeon Master's retries, the game now says why in one plain line (the item isn't here, it was already taken, not that many are left, the adventure's records don't have it, a character can't pay, or a character isn't carrying it) instead of a general line (#2394).
- In The Thornwood Watch, maps, journals, letters, keepsakes and the other unique finds are now listed items that can be picked up as themselves, a saved game gets them in every place the party has not yet left, and a find that is already listed is no longer named a second time in a place's loot (#2394).
- In a saved Keep of Doom game, a find picked up as a listed item stays listed as taken in that room after the party leaves and comes back, so it is not offered again (#2394).
- In the rest of Keep of Doom (Gloamwood, Harrow's Hollow, the Blighted Marches and the Cursed Dungeons), keys, letters, journals, maps, trinkets and magic finds are now listed items too, a saved game gets them in every room the party has not yet left, and a find that is already listed is no longer named a second time in a room's loot (#2394).
- In Keep of Doom's Shadowfall Keep, keys, letters, journals, jewelry and the other unique finds are now listed items that can be picked up as themselves, and a saved game gets them in every room the party has not yet left (#2394).
- A monster slot that names a companion on an older roster is refused too, as for a newer roster (#2027).
- A long narration read aloud with OpenAI voices now starts as soon as its first part is ready and plays the rest part by part, instead of waiting for the whole clip. Its first part is short, so the voice starts within seconds; that can cost one more voice request than before. A stop keeps the parts already asked for, so playing it again asks for none twice (#325).
- A voice clip the voice service has not finished sending within 30 seconds is now given up, with the usual notice that the voice is unavailable, and pressing play again asks for it anew; before, a stalled clip could hold the button for ten minutes or more (#325).
- Reading a long narration aloud with OpenAI voices no longer stops partway: text over the voice service's 4096-character limit is read in parts, joined into one clip (#325). A part the join cannot read, or a text over 8 parts (32,768 characters), gives the usual voice notice instead of a clip with a passage missing.
- A fight's companion memory is no longer lost when the turn ends before it is written: it is now written as the fight ends, and if that takes more than 20 seconds the game goes on without it and records that it was skipped (#2430).
- A retry after an unknown item name now points to the found item's row or a sheet update instead of a substitute, and when a place's listed loot cannot all be read, the Dungeon Master keeps to the rows that were read or leaves that pickup for later (#2394).
- In combat, an enemy or companion whose attack the AI rules can no longer use an ability that is still recharging, or a ranged weapon with no ammunition left (#2419).
- A busy companion memory file no longer holds up the game. A turn waits about five seconds in total for companion memory files, and a new five seconds starts after each answer to a prompt inside the turn, such as a combat action. A file that stayed busy is not waited for again in that turn. A memory write that could not get its file is skipped and recorded, and a companion joining or leaving is kept and written at the next turn. A companion's standing is still read from the file, or from the last one seen this session; if neither can be read, that companion's memory is left out for that one beat. Load's memory repair waits at most five seconds, then is left for later. Exit still lets a running memory capture finish, and each of its memory file waits ends after five seconds (#2306).
- A companion memory reply with no headline, or with a field of the wrong type (such as a tag list sent as one piece of text or a weight sent as text), is no longer saved; the turn goes on without that memory, and memory files saved by older versions still load (#2307).
- The companion memory written when the party leaves a place no longer holds the turn for long: if its answer has not finished after 20 seconds, silent or still streaming, the turn goes on without that memory (#2305).
- A Load or Reset no longer waits for the storyteller to pick where the party starts in another adventure: the pick stops at once, and a late answer is not kept (#1523).
- Character setup no longer passes a provider's own error text to the model with the next request; the retry note names the failure by its type and status only (#2280).
- A companion voice or memory recall whose answer keeps streaming without finishing no longer holds the turn: companion voices get 45 seconds in all and a memory recall 20 seconds, then the turn goes on without them (#2309, #2305, #1981). This holds for a model running on your own computer too, so a slow computer may lose some voices. When a voice is skipped because the AI was slow, the game says so once in the turn: "Some companion voices were skipped this turn: OpenAI was slow." (or "your local model server was slow").
- If a fight's encounter file is missing or corrupt when combat comes back for the next action, the fight is kept and pauses safely instead of stopping the game (#2402).
- If a fight's encounter file stays unreadable after combat pauses for it, the game no longer stops at the next prompt: the next line goes back to the fight, which goes on if the file reads again and otherwise reaches the existing recovery pause, where Load or Reset continue (#2412).
- Headless play still sends the prompt when the party tracker has a field of the wrong type; its state snapshot is marked incomplete (#2404).
- Pause for player consent after repeated failures to start the same automatic combat turn (#2391).
- In combat, an enemy or companion can no longer put an effect on a bystander who is not in the fight (#2419).
- Score answered listed attacks from the chosen row, target, and roll mode (#2387).
- Score an answered attack from its row when the model asks for one d20 while a condition gives advantage or disadvantage (#2400).
- Score an answered attack from its row when the model asks for the d20 before the Second Wind d10, and heal from the d10 in the answer (#2400).
- Refreshed artwork for eight Thornwood Watch and Keep of Doom portraits and creatures; their old animations are removed until new ones are made.
- Refreshed artwork for ten more Thornwood Watch and Keep of Doom portraits and creatures, including first portraits for Scout Neris and Off-Duty Militiaman Garrick and a portrait of his own for the final boss of Keep of Doom; their old animations are removed until new ones are made.
- Refreshed artwork for Scout Elen and twelve Thornwood Watch portraits and creatures, including Thorn-Touched Dryad Sylara's first portrait the game can find; their old animations are removed until new ones are made, and an unused folder of old monster animations is gone.
- New animations for 21 Thornwood Watch and Keep of Doom characters and creatures, replacing the old ones where they existed; Spirit-Touched Hermit Maelo's portrait is now found by the game.
- Scene images use a current OpenAI image model and keep the party, companions, people present and revealed foes recognizable from their portraits on one reference sheet; when the account cannot make them, the button greys out with a notice instead of stalling.
- New artwork and animations for the Thornwood Watch Bandit Warrior, Bandit Sentry and Corrupted Owlbear, replacing the Bandit Sentry's old animation.
- While the Dungeon Master recalls your journey or sets the opening scene, the page and the headless mode keep showing that line instead of a wait line that said the AI service "has your turn" and counted tries while you could already act. A wait line no longer counts tries for a call that has only one, and the note on what Load, Reset and Save do during a slow turn is shown once per turn instead of once for each AI call in it (#1981, #214).
- On the calls of a turn that the game asks again when the AI goes quiet (below), such as the Dungeon Master's reply or a companion's voice, an AI answer kept open by status events (such as keepalives) is no longer cut off as silent. A single try of an AI call the game makes for a turn, such as the Dungeon Master's reply or a companion's voice, now ends after 2 minutes however it streams, as do the calls of setting up a game and of levelling up; building an adventure, and the few turn calls the game makes in its own process (such as updating an encounter), keep their own limits. An answer whose stream ends without its closing event, or on a local server without its finish reason, is asked for again instead of ending the turn or being taken cut short. Load and Reset now also stop reading an answer the game is fetching in the background of a turn (#1981).
- Character setup, choosing where the adventure starts, the adventure choices and leveling up now ask the AI again sooner when it goes quiet: during character setup after 7 seconds without a word, then 11, 16 and 31 seconds; for the starting place and the adventure choices after 5, 8, 12, 17 and 31 seconds; when leveling up after 4, 6, 9, 14 and 31 seconds. When the AI never answers, the game now gives up sooner than before. An AI that is slow every time, up to about 30 seconds before its first word, is still answered, though later than before; a slow answer on one try can be lost when the next tries get no answer. Character setup keeps its own countdown line; leveling up shows each try as a turn does. When the AI answers these steps with a server error, or the game cannot connect, they are retried as before; a try that has run for a minute or more and then breaks off or fails is not sent again, as during a turn (#1981).
- When OpenAI goes quiet, the game asks again after a short wait that grows each time (for the Dungeon Master's reply 5 s, then 8, 12, 17 and 26 s) instead of waiting up to a minute and a half, and says so: "Connection problem: OpenAI didn't respond within 5 s. Trying again and waiting up to 8 s this time (try 2 of 5). Your turn is safe." While the AI is thinking or writing, the wait line says it is working on your turn. A try that runs for 2 minutes without finishing now ends the call instead of being asked again. An optional piece (a companion's voice, a memory, a travel line) gives up after at most 30 s with nothing arriving instead of holding the turn. The travel review keeps today's waits for a quiet AI (#1981).
- When the AI stops responding and the game gives up on a turn, the message now says so plainly: "OpenAI isn't responding right now. This isn't a problem on your end. Please wait and try again in a bit." The words you typed are put back in the input box every time, even when the same words fail again. With a local model server it reads: "Your local model server isn't responding right now. Check that it's still running and not busy with something else, then try again." When the game can't reach OpenAI at all, or its request never gets out, the message reads: "Couldn't reach OpenAI. Check your internet connection, then try again." The same words open the message when the opening scene, a fight, a level-up or an adventure build stops for the same reason (#1981).
- When OpenAI answers with a server error, the game asks again after 1 second and then 2 seconds, saying "Connection problem: OpenAI is having trouble right now. Trying again (try 2 of 5). Your turn is safe." A third error in a row ends the turn with the same message as when OpenAI stops responding, and your words are put back. If OpenAI asks the game to wait more than 5 seconds before asking again (before: 60 seconds), the game stops at once and says OpenAI is asking it to slow down. A try that has run for a minute or more and then breaks off is not sent again; the turn ends with that message. A request to OpenAI that stops going out for 20 seconds (stuck, not just slow) is sent again, and after five such tries the game says it couldn't reach OpenAI and asks you to check your internet connection (before: about seven and a half minutes). In a very busy turn, optional extras such as companion voices now stop while five AI calls are still left, so the Dungeon Master's reply can always try five times (#1981).
- A request the game makes in its own process, such as building an adventure or updating an encounter during a turn, no longer streams on forever: a try that is still going after 2 minutes (3 minutes while building an adventure) is stopped, and that call ends as a failed call does today; it is not sent again. A Load or Reset during the short wait before the game asks OpenAI again is now noticed within a quarter of a second, not only when that wait ends (#1981).
- While a game opens, the opening-scene line now shows each new try when OpenAI is quiet, as a turn does ("Connection problem: OpenAI didn't respond within 5 s. Trying again ... (try 2 of 5)."). If OpenAI never answers, the game says so after one round of tries (about a minute) instead of starting the whole round again first (#1981).
- The game now learns how quickly the AI answers on your computer and sets its first wait from that: once the Dungeon Master's reply, or any other step of a turn, has answered 30 times with OpenAI, the first wait before asking again is the time 95 of every 100 of its tries needed, between 3 and 12 seconds, and each later wait grows from it as before (at most 12, 18, 27, 41 and 61 seconds). Until then the game uses its built-in estimates. A try that was cut off for being quiet counts as needing at least that long, so the learned wait does not shrink below what the AI needs, and a spell when the AI never answers changes nothing. An optional piece of a turn, such as a companion's voice or a memory, never waits longer than its built-in estimate. A missing or damaged file only means the built-in estimates are used. A local model server's speed, which the game already learned while it ran, is now kept between sessions, for each model. The game keeps these timings, and nothing else, in data/response_times.json in its game folder. It learns only from your own games with the real AI service, never from tests or tools, and a hosted game does not learn (#1981).

## [1.2.22] - 2026-12-10

- Restore missing Second Wind pools for older Fighters and offer the action when a use remains (#2385).
- A straightforward travel draft can get one independent review after its first repair (#2384).
- The storyteller can clarify an unclear destination or explain a failed move, and returned input stays out of the transcript (#2384).
- Player characters can use Unarmed Strike in combat even when their saved sheet has no attack row for it (#2382).
- Ask before an ambiguous combat exit and let players choose when to continue a stalled or interrupted fight (#2383).
- A companion's rewritten diary entry now takes the place where it was rewritten (#2389).
- The storyteller is reminded that a companion knows only what they could have heard or seen (#2388).

## [1.2.21] - 2026-12-09

- Companions now keep a diary. They write a page when the party moves on and read it when they speak, so they remember what was said, promises, feelings and things told to them in confidence, and keep those confidences in character. This adds one small background model call per companion at each location change (#1403).

## [1.2.20] - 2026-12-09

- Keep companion memories from earlier turns when a fight ends (#2300).

## [1.2.19] - 2026-12-09

- Honor session stops during legacy character effect classification (#300).
- Allow up to 20 resource or effect records in an adjudicated combat action (#276).
- Stop the session when an encounter update hits a read-only save (#207).
- The desktop startup dialog identifies known rules engine failures without displaying the engine path (#1929).
- Reset dialogs omit the internal backup path from their note (#2272).
- Ordinary story drafts omit the startup welcome instruction from their context (#2085).
- Saving through chat now shows the game's actual save result (#2328).
- When a travel destination is unclear, the game asks where you want to go (#2327).
- The short-rest summary shows Hit Dice that can still be spent to heal (#2320).
- Ordinary automatic attacks now require a living opponent in both combat ruling modes (#146).
- Companions remember conversations during long stays without repeating memories after loading (#2300).
- Independently granted stat-block conditions with the same effect name now keep their own lifetimes (#1898).
- Combat history omits synthetic player input for effect-clock windows (#1961).
- Adventure summaries receive conversation text without internal message fields (#2051).
- Local model pauses during character setup now show setup retry guidance (#2105).
- Web updates share a five-minute command timeout for the React install and build (#316).
- A monster slot bound to the occupant ID of a companion on an older roster is refused (#2027).
- Module build diagnostics omit raw exception text and tracebacks (#2064).
- Bestiary promotion gives a generic response when the provider fails (#2064).
- Module overview debug output omits raw provider failure details (#2064).
- Required adventure generation failures use the existing toolkit error (#2064).
- Module specification provider failures use the existing module creation error (#2064).
- Loading a save with damaged companion memory keeps the memories that can still be read (#2302).
- A hosted request size refusal stops billed reissues even when the response requests a retry (#2064).
- Verbose module builds omit raw exception details when plot hook generation falls back (#2064).
- Verbose module builds omit raw exception details when plot unification falls back (#2064).
- Hosted Gemini turns stop retrying a typed gateway size refusal returned by the provider child (#2326).
- A weapon hit with Hunter's Mark or Hex now uses one concentration save for its combined damage (#1890).
- Character sheets show the reduced speed of a character wearing heavy armor without the Strength it requires (#2110).
- A second browser tab gets an immediate notice when a web update is already running (#316).
- Turns and adventure specifications stop retrying oversized hosted gateway requests under the ordinary retry policy, and the toolkit omits the error traceback (#2064).
- Replacing a combat concentration effect now retires the displaced target from the original caster's concentration (#2174).
- Outside combat, companion voices receive their own recent dialogue and gestures to reduce repetition (#2321).
- People recorded as dead and the player character can no longer be added to a fight as monsters (#2022).
- Hosted games label AI requests to the gateway with their task ID so support can trace delays (#2060).
- Moving to another adventure now sets that adventure's own opening weather and political climate, or leaves them unknown when it declares none, instead of keeping the last adventure's (#2074).
- In character creation with point buy, ability scores sent back exactly as the summary shows them no longer count the background increase twice; the scores stay as they were (#2112).
- A companion's memory from another adventure no longer counts as a memory of the current place when both places have the same location id (#2304).
- Keep Start ready if the background welcome retries after play is available (#1833).
- When a character sheet checker prompt file is missing, the checker now reads an exact copy of that file instead of older built-in text (#361).
- The game records failed character backups during combat in its diagnostic log (#2277).
- The Companion voices switch explains when to turn voices off for local models (#2294).
- A storage container created with an empty name now gets the usual default name on every creation path (#373).
- Headless starts require all six ability scores to be whole numbers from 3 to 20 (#2108).
- Companion voices can be turned off from the top bar, which sends fewer requests each turn (#2294).
- Refreshing companion context after the storyteller replies no longer retries unchanged fallback profiles (#2295).
- A companion listed twice in the party or in a fight no longer stalls the turn (#2295).
## [1.2.18] - 2026-12-07

- Character creation can continue when a saved menu reply carries malformed choice or pause details (#2284).
- Character creation can continue when a saved menu reply is too deeply nested to read (#2282).
- The DM gets the usual fight setup correction when a participant position has too many digits (#2271).
- Character creation asks for another review when the reviewer sends an unreadable, deeply nested response (#2281).
- A companion's plain attack on an enemy defeated earlier in the same exchange no longer forces a new ruling (#1797).
- The character-creation retry warning shows only the error category and HTTP status, never text from the provider (#2058).
- Two headless launches no longer collide on a shared temporary file during static refresh (#1820).
- Attacking a party companion who is watching a fight no longer makes them join as a hostile (#1908).
- Character creation asks for another reply when the guide sends an unreadable, deeply nested response (#2115).
- Later swings of a Multiattack account for conditions applied by earlier swings (#1893).
- The top-down module creator keeps a room's DM instructions when it repairs or hardens the room (#2245).
- Finished fights show seated sleepers awake when the fight ends their sleep (#1958).
- The DM reply check now asks for a corrected list when a fight setup gives people or monsters as a number or a boolean (#1988).
- The top-down module creator no longer mistakes a deliberate stop for a build failure (#2245).
- One effect with an invalid expiry no longer stops other effects from ending (#2174).
- An enemy's ranged attack now has disadvantage against a prone target (#1898).
- The module creator keeps a room's DM instructions when it adds NPC guidance (#2265).
- The module creator can link a puzzle to the item it rewards (#2247).
- The module creator can mark quest items, keys and puzzle rewards as tracked items (#2247).
- The module creator can publish typed item packs and typed loot rows when a build supplies them (#2247).
- The storyteller is reminded to record a puzzle as solved when the party takes its reward (#2247).
- The Keep of Doom chapel amulet can be taken in the same action that opens its compartment without losing the turn (#2247).
- Newly created adventures let a party try a puzzle again after a failed finishing roll (#2246).
- The Keep of Doom ward circle can be tried again after a failed rite, and its finishing roll is easier (#2246).
- A one-of-a-kind item a room lists can no longer be picked up twice after it changes hands (#2251).
- A badly formed storyteller reply no longer stops a combat turn or the reply checking tool (#2250).
- A badly formed storyteller reply no longer loses the turn while a reply is being published (#2248).
- Newly created adventures can award experience for puzzles and let the game roll damage from hazards (#2239).
- Solving a listed puzzle now awards experience to the party once (#2239).
- Settling a listed threat through negotiation, surrender, or a takedown now awards experience once (#2239).
- When a character fails a check for a declared hazard, the game rolls and applies the damage once and the Dungeon Master describes what happened (#2238).
- Turn checks now respect the stops you choose when traveling (#2237).
- A declared opening action expires after the first combat round, so it is not suggested after a later recovery (#2235).
- Companion join and leave checks now use less context on OpenAI and Local/Custom (#2208).
## [1.2.17] - 2026-12-04

- Adventures made by the module creator can now mark their final fight for the same boss balancing, and a generated boss without a rating still gives XP (#2223).
- Loading, resetting or quitting while a new companion's sheet is being saved no longer lets that companion slip into the next game (#2227).
- The module creator now keeps every plot hook it wrote and only adds new ones, and its old standalone shortcut points to the full creator (#2224).
- The module creator now fixes enemy group sizes the game cannot count and rounds unusual monster ratings to the nearest real one (#2221).
- A companion recruited with a made-up job now gets a real class so they can level up, and keeps their job as their story role (#2222).
## [1.2.16] - 2026-12-04

- When the DM asks to level up a companion who cannot level up yet, the game shows the reason again instead of going silent (#2220).
- Before a marked boss fight, the DM now sees only as many optional enemies as the party's budget allows (#2218).
- A marked boss fight now trims extra copies of optional enemies to fit the party's size and level, never below the adventure's minimum (#2215).
- A companion's advancement is now told by the DM in the third person and about that companion alone (#2214).
- The place updater can no longer rewrite an adventure's plot hooks or exits, and the DM and checker follow an adventure's leads through their checks (#2210).
- A page that joins a starting game now keeps its input closed until the first setup question is on screen, on Start and on reconnect (#2197).
- A companion who has earned advancement now advances between turns, told in the story (#2209).

## [1.2.15] - 2026-12-02

- New adventures are told how a one-task helper leaves the party (#2201).
- The companion creator is now told how to record a shield, so an ordinary shield counts once in armor class (#2188).
- The Thornwood Watch: the DM is no longer told to remove a one-task helper the game has already released (#2201).
- The Thornwood Watch: the grove's DM notes now say when the shrub and the wolves act (#2195).
- A fight no longer pauses when the game rolled the player's damage itself or a target's armor class changed during the round (#2190).
- A refused party change no longer leaves the turn's travel cancelled (#2189).
- Pressing Start from two pages at the same moment now starts one game, and the second page joins it (#2077).
- The DM's checker now sees the current place's exits (#2192).
- The travel narrator gets the time since the last visit in days, hours and minutes (#2193).
- The DM's plot status keeps unfinished side quests of a completed plot point (#2191).
- The Thornwood Watch: the bell quest now has a lead to the spare crystal and to the clapper (#2194).
- Loading or resetting a game no longer stops a toolkit module build running in the same program (#2015).
- The standalone module checker now validates the context index against authored areas when the played areas or played context are absent (#2131).
- Loading a save with an unusable companion sheet or a world file the engine rejects now stops before changing your game (#2178).
- The module creator can now mark people whose duties keep them from joining the party, so they stay at their post (#2148).

## [1.2.14] - 2026-12-02

- A person who is in service, such as a ranger at a command post, can now help the party for one local task and returns to duty when it ends (#2148).
- Casting a second concentration spell in a fight now ends the one your character was already concentrating on from before the fight (#2174).
- Spells you choose through a class feature at level-up now appear on your character's spell list (#2171).
- Someone with a post, such as a garrison commander, now returns to it after the party leaves them behind somewhere else (#2165).
- Harmful conditions a fight puts on your party, such as being poisoned or frightened, can now end when the fight ends. Being turned to stone, exhaustion and invisibility are not affected (#2174).
- Character creation: if the guide writes a spellcasting focus or holy symbol down as worn or held, the game now sets it right in the same reply and has the guide tell you once that it stays carried, so the sheet and the guide's words agree (#2147).
- When you level up, your sheet and the level-up summary now show any new spell slot level and how many slots are available. Newly gained slots start empty and refill with a long rest (#2169).
- When you choose a subclass at level 3, the DM now also offers its extra choice, such as a druid's land type. If your character missed recording that choice, the DM offers it at a later level-up when it can be made in full (#2168).
- A condition that comes with a timed effect, such as being poisoned for an hour, now ends when the effect does, outside a fight too (#2162).
- Module creator and module check: when a new module writes the same character's name at two or more places and nothing marks them as one person, the build log and the module check now say so, place by place; in play each such place has its own person of that name, as before (#2150).
- Module creator: the step that writes each area's story now sees who is at each place, and is told that a story step names someone to deal with only when it ends with them gone from that place (defeated, surrendered, departed, joined the party or dead), never someone the party only talks to. A step that names someone who is not at that place no longer keeps that name: it is counted in the build log and left out, so the step closes by the place to visit or by the storyteller, as before (#2150).
- Module creator: the main villain now reaches the model that writes his place already marked hostile and with the module's own line about him, so he is written as the enemy he is; if the model leaves him out, the short entry added for him is marked hostile too, where before he could start out indifferent (#2150).
- Creating a new adventure with an OpenAI model works again: the step that writes each area's plot sent a reply format the provider refuses, so every new adventure stopped there. A story step whose completion names no place to visit and no one to deal with is now left for the storyteller to close, as before, instead of stopping the adventure (#2158).
- Module creator: it now asks that each new place's notes say where a foe the story depends on is when the party arrives and what makes it act, leaving a party that is still unseen free to watch, talk, withdraw or strike first; that what the party must know to move on is never behind a single check or answer; and that a smarter way through a fight too hard to take head on is a check the party can make while scouting. A new module's main villain is now named to the model with the module's final place, so it writes him into that scene. That is now the one place chosen for him: when the model has written him anywhere, nothing more is added (before, a second short entry was added wherever the story's last step pointed, which could be another area); only when he is left out is the short entry added, at that place, and the step that merges repeated characters never removes it (#2150).
- The Thornwood Watch: Malarok now waits at the Voidstone Altar, in sight from the edge of the ruins, and he and his guards fight as soon as they see you, while a party still unseen can watch, withdraw or strike first. Before you first leave the Rangers' Command Post, Commander Elen now names the three bell towers and what is wrong with each, even if Rusk will not talk; the bells above her table only echo the towers. When the stronghold falls, the rangers she sent for it go home (Gareth may stay if you win him over), and scouting the stronghold from cover can show that its sentries stand apart. These changes reach new games and a Reset of the module (#2150).
- The Thornwood Watch: the Bandit Trail ambush is still there, now with a clear rule: one Stealth check for each crossing, and a passed check lets you spot the bandits first and slip past or strike before they do; ringing all three tower bells again warns you where they wait, and the East Tower bell can now be freed and rung once its thorns are gone. Commander Elen now advises ringing the bells and searching the Wolf's Den before taking the trail, and once you have seen the bandits' stronghold you can ask her for help: she sends Ranger Marcus, and Ranger Gareth if you rescued him, to fight beside you there, and Gareth may stay with you afterwards if you win him over. These changes reach new games and a Reset of the module (#2146).
- At the start of a fight, the check that reviews the opening scene now follows the house rule: a party member, companion or other person at 0 HP is unconscious and stable, only a monster at 0 HP is dead, and nobody at 0 HP is targeted (#2147).
- When a fight begins and the game offers your declared first action back to you, answering with your own words (such as "Send it as is.") no longer loses that action: the combat narrator now sees what was offered (#2147).
- Mage Armor and Barkskin cast outside a fight now take effect: the character sheet accepted only some of the game's own effect forms, so these two spells were refused every time, even though the story said they worked (#2147).
- A companion travelling with you now always fights beside you when a fight starts where you are, unless you told them to stay out of it: the game no longer lets a standing companion watch from the sidelines or be left out of the fight (a companion who is down, or who has left the party, still can), and a companion who objects to a fight still fights and says so in the story (#2147).
- Companions no longer lose their recalled memories on some turns when several companions travel together. The step that picks which memories each companion recalls was being cut off before it finished, so on those turns they spoke without them (#2147).
- Rolls for searching, sneaking and the like keep the difficulty the storyteller set, so they end in a clear pass or fail instead of a bare total, and a roll asked without one now gets one (#2151).
- Monsters waiting in ambush that never noticed the party can be caught by surprise when the place says so (#2151).
- A Stealth check you pass at a place now holds there on later turns, until you leave, fail one there or a fight opens there, and the fight it earns opens with the enemies surprised; a check rolled before you travel does not carry over (#2151).
- A person who lives at one place in the adventure is no longer created a second time somewhere else, and their experience is no longer paid twice (#2151).
- An enemy that is present stays in the scene when a search for it fails, unless the place says it is hidden (#2151).
- When you make a character, a spellcasting focus or holy symbol is simply carried, never worn or held, and your character is saved that way. If you say, while choosing your gear, that your character holds or wears it, the guide tells you it is carried and comes to hand whenever you cast (#2147).
- When the AI service rejects a request in a particular way, the game now waits a few seconds and quietly tries once more before telling you it did not answer (#2164).

## [1.2.13] - 2026-11-29

- Keep of Doom is ready to play through: every creature on the way to Sir Garran now has its own stat block, so the guardian of the dungeon key and the final battle are no longer made up mid-fight; the fights on the main path and at the ward circle are sized for a level 3 party of four, with Sir Garran's chamber as the climax; the main quest closes when Sir Garran's fate is settled, and back in the village Elder Mirna pays each of you 100 gold pieces; Old Tommen's shade and Cira's cellar spirit can be found, the old bronze key and Morvath's skull key open doors in the keep, Scout Elen's story matches The Thornwood Watch, and the deed to the keep is an item you carry. These changes reach new games and a Reset of the module (#2142).

## [1.2.12] - 2026-11-29

- The Thornwood Watch reads more cleanly: Trader Sila now hands over the key to her stolen chest and rewards its return with a Potion of Healing for each of you and fair prices, the fate of the captives taken north is told at the Nexus, the Crow's Hand is named as Gorvek's gang, the tracks at the Ambush Site no longer call the bandit stronghold Malarok's, Scout Neris starts out friendly, the Wolf's Den Cave now shows why the corrupted wolves came south and hides a fallen ranger's gear, his patrol badge for the outpost and a trail north, random encounters in the Thornwood Wilds use creatures the module has stat blocks for, and a few stale lines in the module notes, README and player guide are corrected. These changes reach new games and a Reset of the module (#2127).

## [1.2.11] - 2026-11-29

- The README now opens with what the game is: a never-ending adventure with an AI dungeon master that plays by the rules, on the Firelight Engine, so the story is told accurately and carries on from module to module. It also has a section on playing locally with the Firelight DM model in LM Studio (#2137, #2138).
- In combat, a hit the DM rules without a dice score now shows its damage line ("Longbow damage on the bandit: 9, as ruled."), and the level-up summary shows spell slots as current/max ("Spell slots 1: 0/2."); a Stealth check you pass just before the DM starts a fight now leaves the monsters surprised, unless the DM says otherwise (#2127).
- When every main quest of an adventure is closed, the journal now says so under Current Objectives: "<adventure> is complete. Every main quest is closed." (#2127).
- The Thornwood Watch is fuller and holds together: its creatures have stat blocks, a new ambush on the Bandit Trail and a deeper cave chamber, keys, charms and offerings you can carry, a way to break the Voidstone, a ranger to save at his camp, and an ending in which Commander Elen rides to Harrow's Hollow and does not join the party (#2127).
- When your character has earned a new level, the DM now brings it into the story on a quiet turn and asks whether you want to advance (at most three times per level), the line you see when a turn cannot settle no longer asks for "one step at a time" unless the trouble was travel or the order of actions, and the review no longer calls a quest the game closed a refused travel update (#2127).

## [1.2.10] - 2026-11-28

- During character creation, a Weapon Mastery pick must now be a weapon your class can master, such as a Greatsword; a mastery property such as Topple is refused and the guide asks you again (#2090).
- With LM Studio and other Local/Custom servers, character creation now asks the server for the game's reply format, and falls back to today's plain request if the server refuses it (#2090).
- During character creation, a reply from the AI that was cut off partway is no longer shown to you or kept; the game asks again, and if every try is cut off it shows the usual "AI provider did not answer" notice so you can try again (#2090).
- With LM Studio and other Local/Custom servers, character creation now gives the model a short overview of the classes, species, backgrounds and creation rules, so it keeps your choices straight (#2090).
- During character creation, a reply from the AI that came back garbled is no longer shown to you as raw text (#2090).
- During character creation, if the AI sends your ability scores with your background's bonus already added in, the game now keeps your base scores instead of refusing them (#2090).
- During character creation, when the AI's reply could not be used after your character was complete, the AI now shows you the whole character so you can approve it or say what to change (#2090).
- During character creation, an alignment written with different capital letters (such as "Lawful Good") is now accepted, and the AI is told which alignments it can choose from (#2090).
- During character creation, a choice written by its full name, such as the spell "Cure Wounds", is now accepted; when a pick is refused, the AI is told which options it can choose from (#2090).
- During character creation with rolled ability scores, when the AI tries to use numbers that are not your roll, it is now told your rolled numbers so it can place them correctly; with LM Studio and other Local/Custom servers, the AI also sees your roll at the top of every turn (#2090).
- With LM Studio and other Local/Custom servers, once your character is complete the game shows you its own character sheet beside the AI's summary, so you can check the build before you approve it (#2090).

## [1.2.9] - 2026-11-27

- In character creation, after you change class, the guide no longer refuses a skill your old class had when your new class offers it too (#2090).

## [1.2.8] - 2026-11-26

- In character creation, the guide no longer tells you your species already gives you a language; you choose your two languages, such as Dwarvish for a dwarf (#2090).

- In character creation, the guide now asks about an item inside a gear package, such as a holy symbol, without asking the package again, so it no longer has to correct itself (#2090).

- In character creation, when you turn down the alignment the guide suggests, it now offers another instead of keeping the one you turned down (#2090).

- In character creation, a look or bit of history you give the guide now goes into your character's saved details, instead of being described but not kept (#2090).

- In character creation, the guide's summary now shows what your character wears and holds exactly as the game will save it (#2090).

- In character creation, the guide no longer fills in a choice it is still asking you about; it waits for your answer (#2090).

- In character creation, naming an expertise before choosing its skills no longer makes the guide refuse it; the guide keeps it until the skill is chosen (#2090).

- In character creation, when OpenAI stops answering, the game now retries when its countdown ends instead of waiting without end (#2090).

- In character creation, saying you want to start over now begins a new character with nothing of the old one kept, instead of pausing setup (#2090).

- In character creation, the build you are shown lists what your character wears and what they hold on separate lines, and the guide asks for the part you have not said (#2090).

- In character creation, the guide no longer puts on file a choice it only suggested, listed or asked about, what your character wears or holds included; it waits for your answer (#2090).

- In character creation, when the AI provider is unavailable, the game now says so beside the story, with the provider's name, and tries again by itself every 16 seconds within the turn's limit; "Setup paused" is now a notice from the game (#2090).

- In character creation, when OpenAI sends nothing back for about 20 seconds, the game now says beside the story that OpenAI isn't responding, that this is not the game's fault or yours, and when it tries again; the pause after the last try gives the same reason (#2090).

- In character creation, the guide now tells you everything in its own words, the finished character included: the game no longer prints its own lists, summaries and notices beside it, and you still answer the menus by number, by name or in your own words. The guide and the menus speak as the Dungeon Master, and the guide asks about one or two decisions at a time (#2090).

- Character creation on your own AI server asks again more times when the server goes silent before it waits for you. With any provider, your next message after that wait now always sends the request again (#2090).

- In character creation, when the guide repeats the ability scores from your character summary, the game now keeps the scores you chose instead of stopping your turn over them (#2090).

- In character creation, a small extra part that the guide repeats in its reply, which the game does not use, no longer stops your turn (#2090).

- A rolled ability score below 8 is now saved as you rolled it; before, the summary showed the rolled score but the saved character had 8 (#2107).

- A human's Versatile trait no longer offers Magic Initiate in character creation, because its spells could not be chosen there yet; a background that gives Magic Initiate still does, and a spellcasting ability is no longer listed as a tool (#2102).

- In character creation, a small mistake in one part of the guide's reply no longer loses the choices you made in the rest of it, and when a turn still fails the game lists what your character still needs (#2090).

- In character creation, a short line now confirms your class, species and background when they are recorded, and any recorded pick that is replaced, so a change you did not ask for is seen at once (#2090).

- The personality details the guide proposes can now be shown in the character summary before you approve it (#2090).

- The character summary now lists which spells are prepared when that differs from the spells known, and a spellcasting ability you picked (#2090).

- Wielding one of a starting stack (one of two daggers) now works: the new character holds that one and carries the rest, and the summary before the save says when a chosen item is carried because the hands are full (#2096).

- In character creation, choosing the same thing twice, or a skill, tool or language you already have from another choice, no longer uses up a pick: the game asks for a different one (#2095).

- A new character's Expertise must be in a skill the character has (#2097).

- A Soldier's gaming set in the starting gear is always the kind chosen for the tool proficiency (#2090).

- In character creation, when a list you gave has one option the game does not offer, the others are kept instead of the whole list being lost (#2090).

- In character creation, the guide can now ask for your class, species, background, ability scores or starting gear before they are chosen (#2090).

- In character creation you can give your character's details in any order, a few or many at a time: the game keeps each one as you give it, and checks it, even when the guide's reply had a mistake somewhere else (#2090).

- Starting gear always comes from the class package you chose; before, the game could record one package and give the gear of another (#2092).

- The character summary you approve now also shows the name, the details you gave and the starting gear, and the game saves the character only after it has shown you that summary (#2090).

## [1.2.7] - 2026-11-20

- If the game is closed before its page opens, the story on screen is still there when you come back (#2086).

- On a hosted game, the top of the play page now shows how much free play is left today and this week (#2072).

- On a hosted game, when today's or this week's free play is used, or free play is paused, Send and Start are greyed out and a line says when you can play again; a turn already under way still finishes (#2072).

- On a hosted game, if free play runs out in the middle of a turn, one line in the story says so and what was kept (#2072).

- On a hosted game, a fight already under way can always be played to its end while free play is used or paused, including after a reload or when starting a game saved mid-fight (#2072).

- On a hosted game, if play has not come back at the time the page showed, the page checks again a few times over the next 15 minutes, then a reload checks again (#2072).

- Asking to go to an adventure meant for higher levels now gets a warning in the story first; if you still want to go, you go (#2081).

- You can no longer leave for another adventure in the middle of a fight (#2081).

- Going back to an adventure you left now puts you where you left it, unless that place is gone; games saved before this change still start you at the adventure's beginning (#2081).

## [1.2.6] - 2026-11-19

- When the game stops a turn that was taking much longer than it should, the message now says it is the game's own limit and not anything you did, and what to do next (#2068).

- Once the Dungeon Master's reply has been approved, the turn now always plays out and is no longer cut off part way for using too many AI calls (#2069).

- A fight that stops because the AI kept giving the same unusable answer now says so and tells you the fight is saved (#2069).

- On a hosted game, the first screen no longer asks you to open Settings or set an API key (#2067).

- After you load a saved game successfully, it now starts by itself instead of waiting for Start Game; if the save could not be loaded, the page says so (#2067).

- On a hosted game, the Debug panel is no longer shown (#2067).

- Saving, loading and deleting a save now say "Game saved.", "Game loaded." and "Save deleted." without file paths or file counts (#2067).

- While a new adventure is being prepared during play, a progress line shows it and you can keep playing; if it fails, a short line says so until you close it (#2067).

- The header no longer shows the place's internal ids (#2067).

- Before a game has started, the character panel says no hero has been made yet instead of an error (#2067).

- On a hosted game, when the AI service keeps failing to answer, the message now says it is a problem on the game's side and not anything you did, and no longer mentions your tokens (#2068).

- Loading a game saved while a new adventure was being prepared now tells you plainly whether it was finished (#2052).

- If the AI service refuses a turn, the game now tries once more quietly, then tells you plainly and lets you reword it (#2046).

- An unfinished new adventure left behind by a crash no longer keeps its name taken for good; the game clears it at a later start, once it is a day old (#2052).

- The Dungeon Master no longer forgets an adventure that is still being prepared when older parts of the story are summarized (#2052).

- On a hosted game the session cost line is no longer shown (#2042).

- If the Dungeon Master asks for a new adventure while one is already being prepared, your turn is no longer lost (#2039).

- While a new adventure is being prepared, setting out for it keeps you where you are until it is ready (#2031).

- When a new adventure is ready, the Dungeon Master now tells you plainly that you can travel there (#2030).

- Building a new adventure makes one fewer AI call (#2032).

- The session cost line now includes the AI calls that prepare a fight (#2036).

- The session cost line now includes the AI calls spent building a new adventure (#2033).

- When the Dungeon Master starts building a new adventure, you keep playing while it is prepared, and the Dungeon Master tells you about the new place once it is ready (#2021).

- A fight no longer makes a monster copy of someone from the story (#2010).

## [1.2.5] - 2026-11-14

- Changing the Local/Custom address or model while an adventure is being built, or the AI provider while the toolkit builds one, no longer switches the build partway: it finishes on the setting it started with (#2018).
- When building a new adventure stops because the connection failed or your save folder became read-only, it no longer first says it is adjusting to a different generator (#2012).
- Loading, resetting or quitting while the game is building a new adventure now stops the build at once, so it no longer keeps spending AI calls or adds that adventure after your Load (#2014).
- When the game builds a new adventure during play, the build now has its own limit on AI calls, sized to the adventure, instead of drawing on your turn's (#2011).
- When a fight brings in more of a module's own creatures, the game now uses that module's own stats for them instead of making new ones, so they fight as the module describes and the fight starts sooner (#1997).
- In the toolkit, building a module now stops at the first failed step when the AI service can't be reached or refuses, and says why, instead of carrying on (#1995).
- On a hosted game, a connection problem now says it is on the host's side and asks you to wait, instead of naming OpenAI and asking you to check that you're online (#1995).
- The Settings test for a local or custom model server now answers after one try, instead of quietly trying up to three times (#1995).
- When making a picture or the Dungeon Master's voice fails for a moment, the game now tries once more and counts that try, instead of up to two hidden tries; pictures made in the toolkit now count toward the session's spending too (#1994).
- When the game puts your last action back in the empty box after a turn it couldn't carry out, a line under the box now says so; it goes away when you change or send the words, and nothing is sent for you (#1990).

## [1.2.4] - 2026-11-13

- In the module toolkit, names given for packs, monsters, NPCs and modules can no longer point outside their folders, and a character sheet is only read from the characters folder (#1998).
- On a hosted game, the server now refuses changes to the AI provider, keys, local endpoint and updates, and does not serve the module toolkit; these belong to the host (#1995).
- In fights where someone nearby has no character sheet yet, the game no longer shows an error about a missing file (#1984).
- When the AI service can't be reached or refuses while the game is building a new adventure, the build now stops at the first failed step and says why in a "Connection problem:" or "Account problem:" notice, instead of carrying on; nothing in your game is changed (#1981).
- When the game can't reach the AI service, or your account has a problem, it now says so in a plain notice that starts with "Connection problem:" or "Account problem:" and tells you what to do, instead of speaking as the Dungeon Master (#1981).
- When the AI service goes quiet in the middle of an answer, the game now tries again after a minute and a half, or two minutes for a model set to think harder, instead of ten minutes, and stops after three tries; a model running on your own computer still gets the time it needs (#1981).
- When the AI service has a brief failure while a new adventure is being built, Load and Reset now stop the game's retries at once (#1963).
- In adventures the game writes for you, quests that are set to finish when you reach a place or deal with someone now finish on their own when you do (#1982).
- Known limit: with Gemini, one step of building a new adventure that takes longer than three minutes is cut off and treated as a failed step (#1981).

## [1.2.3] - 2026-11-13

- When the game is waiting for your roll and you type something else, it now reads your words against the roll it asked for, not against whatever the Dungeon Master said last (#1975).
- In The Thornwood Watch, three walks now take the same time in both directions, instead of a general estimate one way (#1976).
- When the Dungeon Master starts a fight and also says that you fight on your own party's side, or that a monster fights against you, the fight is no longer sent back to be written again over that; it starts as it would have without it (#1967).
- When you come back to a saved game, the Dungeon Master's welcome now knows exactly who is travelling with you, including when no one is, so it no longer brings along people from earlier in the story who are not with you (#1969).
- When creatures that ran off earlier come back to fight you, the game now brings back those same creatures for the fight, so the Dungeon Master no longer has to be corrected before the fight can start (#1953).
- When the game can't carry out your turn and nothing in your game changed, the words you typed come back in the input box exactly as you typed them, so you can send them again or type something else; in the terminal, pressing Enter on an empty line sends them again (#1960).
- When creatures that ran off, left or gave up earlier come back, the Dungeon Master can now bring back those same creatures instead of new ones, and creatures that were beaten can no longer be brought back that way (#1953).
- When the Dungeon Master starts a fight with a group of creatures the game records as gone from the place, the fight is no longer set up on that empty record or on another group there; the Dungeon Master is asked to bring back those who ran off, or to fight new creatures (#1953).
- In a fight, a saving throw the game rolls (a companion's, or yours when a monster's attack forces one) is no longer described to the Dungeon Master as one you rolled; a save where you rolled one die and the game rolled the other now names who rolled each (#1944).
- After a fight, its summary and the story that follows now say when someone was asleep as the fight began and was awake at its end, so a sleeper who woke during the fight is no longer told as still asleep or senseless (#1952).
- When the Dungeon Master's opening of a fight gets the same error again, the game no longer keeps asking over and over: the fight stops there and is saved, so you can load your game and go on (#1956).
- When the check of a fight's moves gets the same broken answer again, the game no longer keeps asking over and over: the fight stops there and is saved, so you can load your game and go on (#1954).
- When the Dungeon Master starts a fight with someone the game records at another place, that person is no longer seated in the fight while their record stays behind, which lost what happened to them there: the Dungeon Master is told where they are, and the fight goes on without them unless the story brings them here first (#1936).
- When the Dungeon Master links one person's record to someone else in a fight (a companion given an enemy's identity, for example), the fight is no longer set up that way: the Dungeon Master is told whose record it is and asked to put it on that person or leave it out (#1937).
- After a fight, its summary and the story that follows are told how everyone who took part ended up (hit points, conscious or not, conditions), so a sleeper who woke during the fight is no longer described as still out cold; and the fight's narrator is told when a timed effect such as a sleep ends (#1946).
- A fight no longer asks the Dungeon Master for the enemies' moves over and over when the same error comes back: the turn now stops there and is kept, so you can go on from it (#1945).
- When you leave a place, the game no longer rejects the Dungeon Master's update of it for keeping the adventure author's notes exactly as written, which could slow your departure and lose the record of your visit (#1942).
- A melee hit on a paralyzed or unconscious target is now a critical hit even when the roll was below 20, as the rules say, for monsters, companions and you alike, though not yet for a monster from an adventure you made yourself (#1901).
- A sleeper woken by the first blow of a monster's attacks is no longer hit as if still asleep by its later attacks (#1901).
- An enemy the story says is paralyzed, stunned, asleep or otherwise unable to act now loses their turns until the story ends that condition, as the rules say (#1894).
- A party member the story says is asleep starts a fight asleep and wakes on a hit or at the end of the first round, and one the story says is paralyzed, stunned, petrified or incapacitated starts it held once the Dungeon Master confirms it (#1894).
- A fight where nobody could act is not started, and one where everyone is held with nothing due to wear off ends in a standoff where neither side wins and the story goes on (#1894).
- In The Thornwood Watch, one check is now written in the adventure's own check format, so leaving that place no longer risks a slow turn and a lost update (#1878).

## [1.2.2] - 2026-11-11

- A companion in your party is no longer put on the enemy side of a fight while they are still with you. When the Dungeon Master tries, it is asked to seat them beside the party, or, if they will not fight beside you, as an onlooker whose objection is told in the story (#1935).
- Attacking a sleeping person outside your party, including one beaten in an earlier fight, now starts a fight with them still asleep, instead of the blow being told in the story with nothing recorded (#1894).
- A monster made during play can no longer have two attacks of the same name beside its Multiattack, which left one of them unusable; the game asks for the stat block again. Bandit Captain Gorvek's Multiattack is now written out (a scimitar and a dagger attack), the same two attacks he made before. A stat block whose attack spares some species (as the ghoul's Claw spares elves) must now name one of the game's species, so a misspelled name is caught instead of quietly sparing no one (#1934).
- A monster can now use an attack that is not part of its Multiattack. Before, a ghoul that chose its paralyzing Claw made its two Bites instead, so the Claw and its paralysis never happened in play. As the rules say, the Claw does not paralyze elves or undead: they take its damage and make no save (#1905).
- When you say what your character does, they now do it: a companion or a bystander may object or react, but no longer stops your action before it happens or decides that you hold back; how it turns out is still up to the dice, the rules and the fight (#1922).
- When the Dungeon Master narrates the death of someone who is standing right there and still has hit points (a sleeping ranger you strike, for example), the game no longer records them as dead: the Dungeon Master is told they are alive, and if your action aimed a weapon or spell at them, a fight starts with your attack (#1921).
- Someone recorded dead now stays dead: the Dungeon Master can no longer bring them back as if they had only left, start a fight that includes them, or add a new companion with their name and sheet, and is told why (#1902).
- On a computer the rules engine is not built for (a Mac, or an ARM processor), the game now stops at start with one plain line saying it runs on Windows and Linux on x86-64 and where it looked for the engine, instead of starting and then refusing every roll, attack and item change; the README no longer lists macOS (#1920).
- A ghoul's paralyzing claw now wears off at the end of the paralyzed creature's next turn, as the rules say. Before, it lasted to the end of the next round, so a character who acts before the ghoul lost a second turn, and creatures acting after that character still got advantage against them (#1914).
- When you attack someone who is asleep, the fight now begins with them still asleep instead of being refused: your first blow has the advantage, and they wake when they are hurt or when the first round ends (#1900).
- In a fight where someone only watches (an onlooker who takes no turns), effects that last a number of rounds now run out on time, and a creature that was surprised now gets its turns from round 2. Before, Bless and similar effects never counted down in such a fight, and a surprised foe never acted (#1919).
- A fight you start where no one is actually against the party (everyone is only watching, hidden, or on your side) no longer opens as a fight that can never end: the Dungeon Master is told who is outside the fight and what a fight needs, and answers you again (#1899).
- When you leave a fight and the companions you leave behind have no one left to fight, the fight now ends and the game returns to exploration, instead of your companions taking turns on their own with no foe until the AI-call limit stops them (#1908).
- A critical hit now doubles Hunter's Mark and Hex dice too: the extra 1d6 becomes 2d6, whether the game rolls it or you do, the way the weapon's own dice already doubled (#1890).
- A condition that ends during a combat round on a party member or companion (an effect ending, a held spell dropping) no longer counts for the rest of that round, and the round summary shows the conditions as they are (#1895).
- Monsters now add their proficiency to the saving throws their stat block lists, worked out from their challenge rating as the SRD does: a Keep of Doom zombie's Wisdom save is +0 instead of -2 and a giant rat's Dexterity save +5 instead of +3, and a generated monster that lists saves gets the same (#1906).
- Someone outside your party who is asleep or otherwise unconscious above 0 HP is no longer described as at 0 HP, and the story no longer suggests healing them awake; someone who is neither at 0 HP nor unconscious, such as a captive, is never told they cannot answer (#1894).
- Keep of Doom now ships stat blocks for its Animated Armor, Awakened Shrub, Gargoyle, Gelatinous Cube, Ghoul, Giant Rat, Giant Spider, Gibbering Mouther, Mimic, Shadow, Shambling Mound, Skeleton, Specter, Swarm of Spiders, Will-o'-Wisp and Zombie, taken from SRD 5.2.1, so these creatures no longer get stats made up by the AI at their first fight and are the same in every game. A game already in progress keeps the stats it made up until Reset; playing from source, a `git pull` between fights brings the new stats (#1885).
- Monster attacks now carry what they do on a hit: a wolf's bite knocks a Medium or smaller target prone, and a creature whose bite or claw adds a second kind of damage deals it, with resistances applied to each kind; a prone creature stands up at the start of its turn unless it is grappled, restrained or incapacitated (#1889).
- A fight that was already won when you come back to it no longer opens with a fresh scene before it ends: it goes straight to its end (#1891).
- When every foe in a fight you start is already down or asleep, the fight no longer opens and ends with a summary of nothing: the Dungeon Master is told who cannot fight and what to do instead, such as recording what becomes of someone lying helpless or waking a sleeper first (#1891).
- Someone outside your party who is down at 0 HP no longer answers when you speak to them; the story shows their silence, though a breath or a stir may still show (#1884).
- When you end the life of someone you beat or captured earlier, or set a captive free, the Dungeon Master now records what became of them instead of starting a fight with someone lying helpless or bound; a captive who breaks free and fights back is still a fight (#1884).
- A creature written to attack on sight now attacks when you act in its place, while one written to watch, wait or guard still waits for its cue (#1867).
- When a long trip stops at a place on the way, the reason for stopping now reaches the story you read, even where the place itself looks calm (#1883).
- When you show mercy to someone you beat earlier, such as ending a fallen foe's suffering at their plea, the game now keeps what you did: the Dungeon Master's account of their fate is recorded instead of being turned away, and the DM is shown how to name them when a first try is refused (#1876).
- When a long trip stops at a place on the way, the Dungeon Master now says in the story why you stopped there, shown through what you can see and hear rather than by naming who is there, and that your goal still lies ahead, so your next line can finish the trip (#1862).
- When you set out for a place beyond your next stop, the scene at that stop no longer forgets where you were headed: it ends by offering the road on toward the place you named (#1863).
- When the Dungeon Master asks a companion to join or leave by the wrong name tag, the game now catches it before you see anything, so you get one telling of the moment instead of the scene played out twice (#1863).
- Someone who came along on your last journey is no longer left behind without a word on the next one. The DM is told who is still with you, and on a journey either brings them along or says they stay (#1861).
- When you open a fight with a spell, the Dungeon Master's reply is no longer sent back to be rewritten just because it lists the spell slot after the fight starts: the game moves the slot payment ahead of the fight itself, where it is checked and charged as before (#1853).
- A companion or escort who travels with you is now named in one plain line, such as "Ranger Gareth comes with you.", instead of a line that repeated the place and could read "to Ambush Site" (#1863).
- When you bring someone along or recruit them, the DM now copies that person's record exactly as the game lists it, so the move or the recruit lands the first time instead of being corrected afterwards (#1869).
- When you ask someone who is not in your party to wait and rest while you travel on, the reply is no longer sent back to be rewritten as if your whole party had to rest: their rest is part of the story only (#1869).
- When people who came with you on your last journey stay behind as you travel on, the story of the journey now says they stayed; and people who travel with you now appear in the arrival scene as travellers instead of being left out or described as strangers already there (#1869).
- A person lying beaten at your place who is not in your party can now be healed awake: the DM's heal or potion on their own sheet is no longer refused as "not present" before it is reviewed, and once healed awake they stand there again in the place's record (#1875).
- The known issues now say how the 1.2.1 change for beaten leaders reaches a game already in progress. In The Thornwood Watch, a game started before 1.2.1 keeps the old behaviour: Bandit Captain Gorvek, Malarok the Corruptor and Ranger Thane die at 0 HP. A new game or a Reset has them fall unconscious instead. Playing from source, a `git pull` in the middle of a game brings the change at once, and a leader already killed in that game may then be described as unconscious (#1859).
- The Thornwood Watch now ships stat blocks for its Wolf, Corrupted Wolf, Bandit and Awakened Shrub, taken from SRD 5.2.1, so these creatures no longer get stats made up by the AI at their first fight and are the same in every game. A game already in progress keeps the stats it made up until Reset; playing from source, a `git pull` between fights brings the new stats (#1885).

## [1.2.1] - 2026-11-09

- A fresh install from source with `pip install -r requirements.txt` works again. google-genai 3.0 (released 2026-11-06) stopped installing httpx, which the game uses for its AI calls, so the requirements now list httpx themselves and keep google-genai below 3.0. The Windows installer was not affected. Each release now also carries the installer under the fixed name NeverEndingQuest-Setup.exe, so one link always downloads the newest version (#1856).
- In The Thornwood Watch, Ranger Thane is now one figure, a man the party can talk to, free from the corruption with a cleansing rite and bring into the party, or fight. His journal now holds the personal details that reach him, and the Player Guide no longer calls him hostile from the start (#1837).
- Bandits, their captains and every other hostile person now fall unconscious at 0 HP instead of dying, as party members do; monsters still die. After the fight the Dungeon Master knows who lies unconscious and tells you (#1837).
- After a fight, the DM can now record in one step that a person who surrendered or was beaten later died or left. Before, that step was refused, the record still showed them alive, and they could later join the party (#1837).
- Travel narration now counts an escort who comes with you, so it no longer says you travel alone, and the Wolf's Den Cave's description no longer tells you who is cornered inside before you go in (#1842).
- After a fight, a person recorded as having surrendered or been defeated can join the party in one step from the DM, and the DM now sees that person's id in the place's record. Someone whose fate stands, such as a person who died, is no longer suggested as a new companion under the same name (#1837).
- Someone you ask to travel with you no longer stays behind without a word. If the DM names them wrongly, the game has it fix the name before the scene is shown, and if it still cannot, the journey says they stayed behind (#1841).
- When you cast a levelled spell, the Dungeon Master is now shown the exact name the game files that spell under, so it charges the spell right the first time. It no longer has to guess the spelling, which could end your turn with "I got that a little tangled" (#1840).
- In The Thornwood Watch, Bandit Captain Gorvek and Malarok the Corruptor are now marked in the module data as people, not beasts, ready for the rule that a beaten person on the hostile side is knocked out rather than killed (#1837).

## [1.2.0] - 2026-11-09

- The module validator's command line now checks typed facts too, so a module with a broken one no longer passes there (#1828).
- Arrivals now give the time of day in plain words instead of reading the clock out, and when something you asked for has to wait, the DM offers it as part of the story instead of reporting that it has not happened yet (#1794, #1822).
- In The Thornwood Watch, Bandit Captain Gorvek and Malarok the Corruptor are now one figure each. When one of them falls, no second copy of him stays behind, and the way through the bandit stronghold opens once its fighters are down (#1800).
- If something stops the game mid-turn, the Dungeon Master now says so and Start Game comes back at once, so you can carry on without reloading the page (#1808).
- A spell you declare as your opening action now costs its slot once, when you cast it. It no longer also costs a slot as the fight starts, and on your last slot the cast now resolves. If you do something else at the offer, you keep the slot (#1827).
- In Keep of Doom, the Witchlight Trailhead, the Withered Shrine and the Spectral Clearing read as first written again, in a new game or after a Reset. They no longer carry a past party's wording. The shrine's map and the clearing's clasp are there to find, and the clearing's warding ritual has its dust and clasp in the loot (#1805).
- A Reset's backup now also keeps the items you put in storage (#1815).
- After an update, a new game or Reset now uses the new version of the shipped adventures. A game in progress and your saved games stay as they are. Reset backs up first, then replaces the shipped files, so a hand change to one of those files goes back to the shipped version and stays in the backup (#1810).
- Reset no longer changes your saved games. It used to put the areas inside every save of an adventure back to their unplayed state, so loading one afterwards brought back a world you had already changed (#1813).
- In combat, an Off-hand Attack's damage now lands. When your main attack and your Off-hand Attack both hit the same target with a character sheet, the off-hand damage showed on the card and then vanished, and an Off-hand kill of a creature yet to act stopped the game. A game stopped that way goes on at your next line, which finishes the turn you already rolled rather than starting a new action. If the game stopped while the old version was saving such a turn, that hit keeps its old result, or the game asks you to Load or Reset (#1806).
- In combat, when the game asks for Magic Missile's dice itself, you roll each die, it adds 1 per dart, and the damage on the card is the damage dealt. Split darts and casts from items stay with the DM (#652).
- Keep of Doom and The Thornwood Watch now start as stories nobody has played: places no longer remember a past party's visit, the creatures that party killed are back at the shrine, the ward circle and the Keeper's cottage, the ward has one recipe, with its stone and runestones found at the circle, the keep's villain has one name, Sir Garran Vael, and one record, and the Thornwood's scout and spring match their quests (#1776).
- The Thornwood Watch and Keep of Doom now give real results when a character reads a document, follows a trail or opens a lock, so a success finds what the adventure wrote for it. The early quest steps also close on their own once the party gets there; the final steps stay with the DM. Games already started keep their copy; a new game or Reset has these (#1733).
- Heading for a place further off now gets you there in one turn when you know the way. In The Thornwood Watch, the prisoner at the Rangers' Command Post no longer stops every trip passing through it (#1724).
- The browser no longer asks the server for its state twice when it connects, which saves about one read in nine (#1782).
- Repairing companion memories on an older save now finishes in one launch, however long the journal (#1775).
- If the DM's online voice stops working, the log now says so once in the DM's own words and the story carries on in text, instead of showing an error on every narration (#1786).
- The browser now keeps what the server advertised when it connects, so state refreshes carry their request ids and a late answer from an earlier request is dropped instead of applied (#1389).
- Enemies still standing when a fight ends now stay in the location's record, so a party that flees from three wolves and comes back meets those wolves, not an empty room (#1783).
- When the game rolls for the player, the card in the log now reads the way a DM would say it, such as "I rolled your three d4s for damage: 3, 4 and 1." (#1777).
- Adventure modules can now hold authored results for what a character reads, tracks or unlocks, and can close a quest once the party reaches the place or ends the threat. Nothing changes until a module uses them (#1733).
- In combat, a player's damaging spell or attack with no roll behind it now prompts the DM to ask for the damage dice, once (#1606).
- In combat, a monster whose action the rules keep refusing now takes the Defend action and the fight goes on, instead of the turn stopping (#146).
- The roll panel now leads with what a roll is for and the input box answers to it, the console shows the same request at its prompt, and a screen reader announces it, so a roll is always asked for even when the narration does not ask (#1734).
- A very long turn keeps its last AI calls for the DM: optional extras, such as companion voices, stop first (#1587).
- A generated image now leaves the log with its narration instead of dropping to the bottom below the newest turn, and an old game's image no longer stays on the log after setup resets that game's save (#1395, #1768).
- Modules built with the story-first builder now start with the opening weather and political climate the builder wrote, so their first game no longer asks for them (#1481).
- A new game no longer announces a temporary-effects upgrade or writes a pre-conversion save before the first turn when it has no effects to convert; a save with effects to convert still gets both (#1678).
- A generated scene image now shows from the game's own saved copy, so it keeps showing after a reconnect or later in the session instead of breaking when the image service's link expires (#1755).
- After a fight, a spell slot the game's summary tries to give back is noted as not applied, and the rest of that turn's healing still happens (#1763).
- A party character's Attack action makes as many attacks as its class gives at its level (Extra Attack at level 5; a Fighter's two and three extra attacks at 11 and 20), so a stated second attack is no longer refused; a multiclass sheet keeps one (#1762).
- A generated image, or its failure notice, that finishes while no browser tab is connected now shows when a tab connects again, and an image failure that arrives during a reconnect is no longer dropped (#1640, #1387).
- A long fight with your hero down no longer stops partway: each downed round gets its own budget of model calls, as your other combat turns do (#1756).
- A check's roll panel now reaches the screen before the command box opens, so the box never opens on a turn that asks for a roll while the panel is still on its way (#1630).
- The combat dice tray sends its dice to the game as typed values beside the sentence it writes, and the game reads those values instead of the sentence; older clients that send only the sentence keep working (#1750).
- Travel shows your arrival as soon as it is narrated; the record of the place you left is written afterwards, before your next turn, instead of before the arrival (#1633).
- A companion's memories from older saves now load when the party list and the character sheet name them differently, such as "Kira" and "Scout Kira" (#1346).
- Travel no longer waits for a second location-update call when the first leaves out a required field such as a location's coordinates; the field is taken from the location as it was (#1633).
- A turn the reviewer keeps rejecting ends less often in "I wasn't able to do that": each review keeps the demands already made, lists everything to fix at once, and accepts reading something the world data gives no details for in general terms (#1727).
- When you ask someone else in the scene a question, a companion no longer repeats it for you; the person you asked answers (#1729).
- The rules check no longer rejects a companion drawing or readying a weapon they carry as part of an attack; a weapon the character does not carry is still rejected (#1740).
- The Map tab no longer counts a room with an empty id as undiscovered, so its undiscovered count matches the rooms it can show (#1707).
- Companions no longer treat their own private guess that something is unknown as fact for the DM, so the scene's real details can come through: a scout can point to the river crossing below, and a leader who says no names what would change her mind (#1724).
- The roll reader now takes "I roll Persuasion" with no number as a request for the game to roll, and a question about a waiting roll (such as "Does the lock give?") no longer gives the roll up (#1728).
- In The Thornwood Watch, Scout Neris is back at Scout's Watch at the East Tower, where the location's own text places her, so the DM can have her speak there. Games already started keep their copy of the area; a new game or Reset has her (#1733).
- The DM now sees which quest is next and the places and story of its side quests, so the story moves on when the party reaches the next objective, and a side quest is offered when the main line is blocked (#1723).
- A line you send while the game's connection drops is no longer lost without a word: it comes back to the input box with a note to send it again (#1732).
- A weapon hit you roll the damage for now shows the damage it did once the hit is scored: the dice, your bonus and the total, and any resistance, in one line instead of the dice alone (#1721).
- The DM now asks for one roll at a time, asks again in words for a roll still waiting, and gives each part of a player's line a word in its reply, such as a spell cast before a move (#1722).
- In a hosted game, a refused AI key, quota or model during character creation no longer locks the input or points to Settings the player does not have: the message says the problem is on the host's side, setup choices are kept, and the next message tries again (#1711).
- A spell slot or feature use paid for the spell that opens a fight is now spent only once the fight is ready to start; if the fight cannot be set up, nothing is spent, and the DM is told exactly what was and was not spent (#1731).
- Right after a fight, the DM can now wake or heal a hero who was knocked out (hit points regained, back from unconscious, stabilised); a change the fight itself already made, such as its damage or spent resources, is still not applied twice (#1730).
- With no game started yet, the Load list now shows the saves of every adventure, each with its adventure, and loading or deleting one uses that adventure's save folder; before, it showed only an old shared folder, which is normally empty (#1715).
- Arcane Recovery and other features or items that bring back spell slots (Natural Recovery, Harness Divine Power, Font of Magic, Eldritch Master, a Pearl of Power) now spend their use and return the slot together; a slot can no longer come back for free, and a use is never spent when there is no empty slot to regain (#1680).
- A line of story now always has its message id when it reaches the page, so the page can match it to its picture and to the same line after a reload (#1769).
- Hunter's Mark and Hex now add their extra die on a hit. The damage ask names it ("Roll 1d8 for your Longsword and 1d6 for Hunter's Mark, one number for each."), it works from the dice tray, and the damage line shows it (#1666).
- In combat, a spell attack whose roll was answered no longer ends with nothing done: the DM rules it and asks for the damage (#1781).
- Headless mode's prompt now says in typed fields when the next line answers a roll, in combat too: the dice, a total or one number for each, and a check's reason, DC and advantage. A waiting check no longer shows on a prompt that does not read it (#1811).
- Headless mode says when the game stopped: a fallen party or a paused fight reads `recovery_required`, a stopped turn prompts `resume`, and a stopped game exits `5`, never `0` (#1811).
- Headless clients read the whole game: `start()` waits for a new game's opening scene, `TurnResult.text` carries roll results and damage cards, and relaunching with the same `--character` keeps the saved sheet (#1811).
- Headless script mode ends cleanly at any prompt, can send an empty line with `<enter>`, and no longer documents an exit code it never returned; `new-game` refuses a changed sheet with a typed error (#1811).
- The headless doc matches the code again: event fields, game directories, a resume's cost, and which commands print clean JSON. An unknown message type now names itself in the error (#1811).
- A game with a separate data folder now keeps its lock files there instead of in the install folder, so it can save when the install folder is read-only; without a data folder nothing changes (#1708).
- The README download steps now follow what Edge shows for the unsigned installer (More actions, Keep, then Keep anyway) and say the Windows "protected your PC" box may not appear (#1704).
- In a fight, the damage roll you still have to make now reads "Damage to roll: 1d10, as one total" instead of looking like a result with a missing number, and the damage you rolled is shown as its own line (for example "Fire Bolt damage on Skeleton 2: 1d10 = 6."); what the game tells the AI is unchanged (#1706).
- Load now works from the start screen, so you can load a save before starting a game and without any AI call; after a load with no on-screen transcript, the notice says to press Start Game (or New Game) to resume (#1705).
- A hosted server operator can start the game with --shipped-frontend to use the web player shipped in web/frontend/dist as it is: no file-time check and never a build, so an install without Node.js and with a read-only install folder starts the web player; it is read only from the command line, and without it nothing changes (#1710).
- A new web-dist workflow builds the web player for every commit on main and keeps it for 30 days as neq-web-dist-<sha> (a zip and its sha256), so a hosted install can ship the player without Node.js; the install steps are in the workflow file (#1710).
- With a separate data folder, fights start again: the combat builder, the monster builder and the headless server now load the settings (config.py) from the data folder like the game itself, instead of failing to find them; without a data folder nothing changes (#1717).
- Version 1.1.1 was never published, so its changes arrive in this release, and the README's download line now names the 1.2.0 installer (#1843).

## [1.1.0] - 2026-11-01

- NeverEndingQuest 1.1.0 is the first Windows desktop release: download the installer from the release page (#1681).
- The desktop-windows workflow refuses a version with a hyphen (such as 1.1.0-rc1) and always publishes a full release, never a pre-release, so every install sees every update (#1681).
- A hosted server operator can start the game with --provider-gateway <url> to send the OpenAI and Gemini requests to its own gateway instead of the providers' APIs; it is read only from the command line, never from the environment or any settings file, every helper process the game starts receives it, and without it nothing changes (#1682).
- A Windows desktop app shell now starts the game server and opens the game in its own window, and waits for your turn to be saved before it closes (#1681).
- A Windows installer, NeverEndingQuest-Setup-<version>.exe, now installs the desktop app for your user only and keeps your saves when you uninstall it; the desktop-windows workflow builds it and publishes it with the release on a v* tag (#1681).
- The Windows desktop app updates itself from published releases: it downloads a new version in the background, offers it only on the start screen or after a save, and installs it only after the game has saved and closed; the installer and uninstaller no longer close a running game, they ask you to quit it first (#1681).
- The Windows installer's API-key menu shows correctly and no longer says a key is configured right after you skip it; run from inside a downloaded copy of the game, it installs that copy instead of downloading a second one and no longer creates an empty party file; and it puts the desktop shortcut on the desktop you actually see, OneDrive included, and says where (#1686, #1687, #1688).
- A brand-new install no longer shows the recovery notice for a save it does not have, and opening the game no longer logs a storage error before a game is started (#1689).
- A handoff the sheets cannot support is corrected before it is shown, instead of shown and then contradicted (#360).
- Starting a game no longer loads the module toolkit until a toolkit page is opened (#1682).
- A game uses about a quarter less memory at rest: the model client library loads when first needed (#1682).
- The game can keep your saves, adventures and settings in a separate folder, chosen with --data-dir or NEQ_DATA_DIR; the first start fills it, later starts refresh the shipped prompts and add new adventures without touching anything you played. With neither set, nothing changes (#1681, #1682).
- A launcher such as the desktop app can now start the game on a chosen or free port without opening a browser, check whether a turn is still running, and ask the game to stop once the turn is safe; when the desktop app starts it, the game only accepts requests that carry the app's private key, updates come through the app, and the game never waits for a key press. Your settings now stay in your data folder (#1681, #1682).
- The legacy player, the module toolkit and the module builder now load their live-connection script from the game itself instead of a web CDN, so they work offline and never contact cdn.socket.io (#1681).
- A packaged build of the game can now run its helper steps (the model call, and building combat encounters and monsters) on its own; running from source is unchanged (#1681).
- The game server can now be built as a standalone Windows folder for the desktop app (desktop/pyinstaller/build.ps1), from hash-locked build requirements; a packaged build, or one started by the desktop app, runs as a single process that the app restarts, and uses its shipped React player as is (#1681).
- A GitHub Actions workflow (desktop-windows) builds the desktop server folder on Windows for v* tags and manual runs and keeps it as a 7-day build artifact; it does not sign or publish anything (#1681).

## [1.0.1] - 2026-10-30

- The game now reports its real version and no longer tells a fresh install to update (#1676).

## [1.0.0] - 2026-10-30

- When you head for a place further off, the first step now has to lead toward it; the Dungeon Master can no longer walk you back the way you came (#1635).
- Returning to an adventure no longer has the people around you deliver their news in the welcome-back scene, so your first question doesn't get the same speech twice (#1629).
- When you set off along a road someone can't name, the Dungeon Master now says you don't know the way yet and asks where you head, instead of dropping the move (#1628).
- Asking for a roll to work out something you named yourself no longer gets the Dungeon Master's request refused and redrafted (#1638).
- The Map tab now shows the current area's map: places you have visited, the paths between them, and the roads leading on (#1604).
- When the DM's story has someone you rescued or met walk along with you to another place, the DM now has to record that they came along, so they are there when you arrive instead of being left behind (#536, #537).
- A merchant quoting a price no longer counts as a sale: the Dungeon Master records a purchase only when the story says the coins and goods changed hands, and the checker rejects one made while the deal is still open (#1626).
- Buying more of plain gear you already carry, such as rations or torches, now adds to the existing inventory row instead of starting a second one; magic, charged, worn, weapon and armor items still get their own row (#1627).
- Looking in a storage container on an ordinary turn now tells the Dungeon Master what it holds, instead of "Storage: None" (#1612).
- When an attack or an ambush starts a fight, the DM no longer shows a lead-in line before it, so rule wording such as "begins formal combat" can no longer reach you; the fight's own opening describes how it starts (#1345).
- A quest's log now keeps each choice with whoever made it: when a companion or someone you meet turns something down, the quest no longer records it as your own decision, and the rules check rejects a quest note that does (#333).
- Swapping what a character holds, such as putting away a shield to ready a mace, is no longer refused because of the order the items are listed in, and when both hands are full the refusal names what is in hand so the DM can suggest freeing one (#1520).
- Load, Reset, Quit and a read-only save stop now end a character update's after-save checks and the combat step at once, instead of being logged and carried past (#1656).
- A fresh install no longer opens with "This save has no recoverable on-screen transcript"; that notice now appears only when a save exists (#1659).
- The README now opens with a one-screen quickstart for Windows and Linux, and `python run_web.py` says in one plain line when no AI key is set yet (the game still opens and asks for it in Settings). A `config.py` that cannot be read now gives one plain message and a clean exit instead of a traceback (#1658).
- The armor and inventory checks now read each item's whole description, and a character update that was saved is no longer asked of the model again when a log or check step fails afterwards, so the same change cannot be applied twice (#324).
- The armor repair step no longer writes armor class or suggests a Defense bonus; the engine sets armor class (#1651).
- The full (uncompressed) DM and combat prompts no longer show examples that write how many uses of an ability are left, such as "(0 uses until long rest)"; they now show only the use, matching the rule that the game counts what is left. The compressed prompts the game sends by default are unchanged (#301).
- The old party-tracker quest sync tool is removed: it had done nothing since quests moved to their own record, yet reported success (#335).
- When the rules engine is slow to answer or its process dies, the game now says it is trying again and asks it again instead of refusing the action; Load, Reset or Quit still end the wait, and a cancelled module build ends it too (#1253).
- The quest journal is now told who your character is, so a journal entry no longer describes a character playing alone in the third person, as if they were someone else (#1625).
- A scene image that finishes after the connection drops now still appears, and the Generate Image button no longer stays on "Generating..." after a reconnect (#1396).
- Every item pickup, purchase and charged-item use is now kept on the character sheet, so the rules check sees the whole history instead of only the most recent entries, and repeating an old request no longer spends a charge twice (#1253).
- Travel narration is now told who your character is: the journey and the final stitched arrival get your character's name and the party list, so a character travelling alone is no longer described as arriving with themself. A trip resumed after an interruption now describes the arrival at the time the clock shows there, the same time the journey ends at (#312).
- The DM's view of a character's armor class, hit point maximum and speed now names the active effects already counted in it, so a spell like Shield of Faith is no longer counted twice (#1520).
- Model-capture records are no longer lost when a call passes a setting that cannot be saved as JSON: that one value is left out, named in the record and in the capture error log, and the rest of the record is kept (#1621).
- Combat pauses, the party-defeat stop, a refused combat action and the line telling a downed player how to let the round run now show as system notices instead of Dungeon Master messages (#1615).
- More of the messages the game writes itself, such as a read-only file stopping the game, an unreadable memory journal, a module that could not join your world, or gameplay pausing after a problem, now appear as game notices instead of as the Dungeon Master speaking. In the terminal they read [SYSTEM] (#1611).
- When the provider account refuses the DM's follow-up after the opening scene (out of credit, a rejected key, no access to the model), the game now says the opening scene is kept and how to sort out the account, instead of saying nothing changed and to try that action again (#1228).
- When you answer a companion or another character without saying their name, the one you were talking to now answers; another companion may react, but no longer replies in their place (#1372).
- Switching tabs or apps and coming back no longer leaves older story lines below your latest turn: a reconnect now shows exactly the saved history, and an image whose narration was trimmed from the log no longer appears below the newest turn (#1373).
- A level-up on an account that is out of credit, has a rejected key or has no access to the model now ends with that reason and how to fix it, instead of saying the rules could not read older feature names (#1229).
- When the web game stops on an error, the line that says so is now kept: reloading or reconnecting the page shows it after your last message instead of ending at your message with no reply. A stop caused by a broken output stream no longer says "Connection restored. You may continue playing.", which was not true; it shows the same stop line (#1392).
- Five kinds of message the game writes itself no longer appear on the web as the Dungeon Master speaking: a change on the road that could not be made, your declared first action at the start of a fight, the provider notices ("Connection to ... restored", why a turn is retrying), the notice that the AI could not settle on a starting location, and the setup line that waits for the AI provider now show as plain notices, without the Dungeon Master's name, voice or image buttons. In the terminal those last two, and the road notices, start with [SYSTEM] (#1580, #1511).
- Module building no longer leaves a stuck AI request running in the background when the NPC-consistency, module-typing or route-timing step is slow. Those steps now stop cleanly, and loading or quitting during an in-game build stops them too (#204).
- In a fight, a creature or character immune to a condition no longer gets it from a failed save, a venomous bite or a spell (#1520).
- A second Load or Reset chosen while an earlier Load or Reset is still finishing (in the web page, in headless play, or after the Dungeon Master loads a save) now waits for the earlier one instead of being refused or running beside it. If the earlier one restarts the game, the second gets one plain answer that it was not run; if it does not, the second runs once it is done. A waiting Load or Reset is answered at once when you choose Quit or Exit (#270).
- When a fight's turn is replayed (on commit, restart or Load), the resources an Off-hand Attack spends are now applied after its Action's, in the order the turn resolved them, so an item both spend from ends at the right count (#1594).
- Ending or removing a spell effect, a concentration spell, the effects that expire between turns and the conversion of older saves' temporary effects now wait for a briefly busy character sheet, with a status line, instead of failing or silently skipping the change; Load, Reset or Quit still end the wait, and a read-only save stops the turn at these steps too (#202).
- While a check is waiting you can still type: say what you rolled, ask the DM to roll, ask a question first, or decide not to try; the roll panel stays beside the text box (#1118).
- Combat diagnostics now name why a combat decision request failed from the error's own type, never from the words of its message (#1515).
- The toolkit's AI-written bestiary and NPC portrait descriptions are no longer held to a word count. The requests no longer ask for 100-150, 150-200 or 150-250 words, a complete short description is kept instead of being rejected as too short, a bestiary entry may carry more than 12 tags, and a long portrait description is no longer cut at 4000 characters before it reaches the image model (#262).
- A storage request (putting items into or taking them out of a container) is no longer sent to the AI up to three times after you chose Load, Reset or Quit, or after the AI provider refused it. The turn stops at the first answer, a refusal shows the provider's reason instead of "Storage Error", and a read-only save stops the game there as it does elsewhere (#375).
- In a fight, a party member can now hand an item to another party member: the rules engine moves it between the two character sheets, so it can no longer vanish or be duplicated, and the narrator is told who handed what to whom (#145).
- Recovery, upgrade, restart and character-sheet notices that only the terminal used to show (for example "An older travel record is safely paused") now appear in the game window on the web and in headless play, and a turn that fails after a rejected DM draft now says so there too (#212).
- On a short rest the DM now asks for your hit dice in the story instead of stopping on a "type the result or press Enter" prompt. Say what you rolled, ask it to roll for you, ask a question first or change your mind, and the DM tells you how the rest went after the rules engine applies it; the rules receipt is a system note, not the DM's voice (#1242, #1118).
- When the story starts or ends a condition such as restrained or poisoned, the character-sheet update must now record it, and the rules check no longer contradicts itself about this (#1585).
- When a character sheet is briefly busy, buying, spending, giving and levelling up now wait for it, with a status line, instead of refusing; Load, Reset or Quit still end the wait. A read-only save now stops the turn at these steps too, as it does elsewhere (#1253).
- A game error whose message happens to mention a timeout, a connection or a rate limit is no longer retried as if the AI provider had failed, and Gemini errors outside a turn are now recognised the same way as inside one (#1224).
- A blank AI reply for a companion's memory or an NPC's voice is now retried (at most twice) instead of being dropped, and an NPC voice no longer retries a call the game already retried (#372).
- Shortening a long conversation at a place you have not left yet no longer strips the game's own background notes from the saved conversation; a game saved right after now keeps them (#317).
- Typing a die outside 1-20 on a requested check now says why Use rolls is off (#1117).
- A Save sent while the headless game is still starting now waits and completes instead of failing with "engine is busy" (#346).
- The chronicle written when you leave an adventure now keeps the nicknames, promises and personal details that came up in play, and no longer makes up ones that never did (#318).
- After a model call ends, refused or answered, the progress line goes back to what the game was doing instead of keeping the call's "Your turn is safe" heartbeat (#1088).
- A new adventure's most dangerous regions no longer give their places a danger level the game does not recognise; they are now marked Very High, the highest level a place can have (#1528).
- In a fight, the game now shows "Processing combat round..." as soon as your action is accepted, instead of showing nothing for several seconds while it prepares the companions' voices (#351).
- In a terminal game, the opening scene now shows its progress, retries a silent provider and says when the account is out of credit, as every later turn does (#1538).
- In a fight, a companion now remembers what it was privately thinking, wondering and feeling in the previous round; before, each new round wiped it, so every round started from nothing (#1568).
- Shortening the conversation history no longer stops the game for up to 45 seconds without a word: it now shows that it is still working, a Load, Reset or Quit stops it at once, the turn's conversation is saved before it starts, and when no turn is under way it waits for the next one (#290).
- A travel sheet update no longer gives a new item an id an earlier change in the same trip already holds (#1569).
- When a fight pauses for the player's dice roll, what the companions privately thought and felt at the start of that round is now kept; before, it was lost whenever the round paused for a roll, and a restart keeps any feeling the round brings up from being counted twice (#269).
- Travel storage actions now follow earlier changes in the same trip instead of blocking it, and a new item id in one never repeats an id another holds (#1567).
- Two staged travel changes to the same character sheet now both apply instead of the second blocking the transition (#1549).
- Resetting during character setup in the headless game no longer says your choices are kept just before they are cleared (#341).
- Model replies logged for diagnosis go to the log files only, so they can no longer leak into narration (#1548).
- A named NPC who joins a fight must now be put on a side (against the party or beside it) when the fight is set up; when the DM leaves it out, the DM is asked to say which, so a hostile NPC no longer quietly fights on the party's side. Party companions still fight beside the party without being asked (#1551).
- Storage log lines name the attempt that actually ran (#383).
- The full referee prompt no longer lists updatePlayerInfo/updateNPCInfo as accepted actions (#376).
- When the story frees a character from a condition such as restrained or poisoned, or puts them in one, the game now makes sure their character sheet is updated too, so a condition no longer lingers after the story says it ended (#261).
- Removed the unused NPC auto-level-up module (T086) and its model setting; companions level through the same level-up session (#362).
- A companion keeps their established personality when a profile refresh fails after their sheet changes (#350).
- A spell or effect that takes a character's last hit points when it ends (or when it starts) now leaves them down the same way a blow does: a party member unconscious, a foe dead, on both the character sheet and the fight's roster, instead of listed as alive at 0 hit points (#1550).
- A combatant's action on themselves (such as Second Wind) is no longer dropped from the fight's running record of what each combatant did, which the companion voice lines read: the healing or damage it dealt and its entry are kept (#244).
- A companion remembering an event now recalls everything they did in it, not only the first thing, so a later promise is no longer forgotten (#283).
- The AI's raw starting-location reply (its JSON and reasoning) no longer shows up in the story text in the web or headless game; setup and travel notices now arrive as regular Dungeon Master messages, with the setup menus right after them (#257).
- Technical notes about AI connection retries and limits now go only to the debug log, so they can no longer appear in the game text (#1545).
- A story-first build's one retry is spent before it is claimed, so an interrupted claim can neither grant a second retry nor block the module name, and a briefly locked file no longer discards a finished build during cleanup (#143).
- A fight left running after a mid-session break is picked up again on your next input, just as it is when the game starts, instead of the turn going to the Dungeon Master; if the fight still cannot continue, the game pauses on Load, Reset or Quit (#230).
- A won fight no longer stays active when its wrap-up has to wait for the fight's save file: the wrap-up waits ("Wrapping up the battle...") instead of giving up after 5 seconds, and a Load, Reset or quit during that wait ends it without writing anything (#202).
- The storyteller is now told each turn which character is the player, so it speaks to them as "you" instead of narrating them like a stranger (#189).
- A new module no longer misses its start when the module list is briefly locked right after it is written: the check that reads it back retries (#141).
- Updating an encounter during combat now saves the file safely, so a crash mid-save can no longer leave it cut off (#207).
- Reset retries a briefly locked module file instead of stopping partway and never leaves a restored file half-written (#226).
- Loading a save or resetting while a fight was being built ("Prepare for battle - building encounter...") no longer waits for every new monster and NPC to be generated: the build stops within a few seconds, and a stopped build writes no encounter and no half-written monster or NPC file (#1529).
- A campaign Reset's backup now also keeps companion memories (NPC relationships and episodes) before clearing them, so they can be restored from it (#201).
- Combat no longer scans the wording of character changes for words like "arrow" or "ammo"; those checks only wrote debug log lines, and nothing in play changes (#208).
- Module building, publishing and recovery no longer read a briefly locked folder as missing: only "not found" counts as absent, so recovery retries a busy folder instead of giving up, and a locked destination is never treated as free (#140).
- After a fight (or when the DM is asked to answer again after a refused action), the DM's request now carries the party's current hit points, XP and other stats, instead of only the note written before the fight, so the DM no longer works from pre-fight numbers (#223).
- A module's reset copies (`_BU.json`) are now written safely and checked after copying; if one cannot be saved, the module build (or the joining of a module whose ids collide) fails instead of finishing with a broken reset (#143).
- When the game had told you the AI provider failed and it was retrying, the answer that finally arrives is now announced with "Connection to <provider> restored. Continuing." instead of the story simply reappearing, both in the "welcome back" scene and during a turn. It is said once, and never when nothing had failed (#221).
- When a module's completion was left waiting with no journey in progress, starting the game ran it before any input, with no way to Load, Reset or Quit while it waited on the AI; it now runs under the interrupted-journey recovery, where those stay available (#217).
- Changing the AI provider in the web settings while a turn or the "welcome back" scene is still running no longer switches providers halfway through it: the change is accepted, you are told it is queued, and it takes effect as soon as that turn reaches a safe point, the same way a Save made during a turn waits. When no turn is running the change still applies at once, including the Settings save the startup setup asks for when the provider rejects the key (#113).
- The DM's reply checker's worked examples now match its own rule for starting a fight: an attack on a creature starts combat as the opening move, rather than being played out first, so the checker no longer sees conflicting guidance (#1506).
- When a fight ends, the status bar now shows "Wrapping up the battle..." while the battle summary is written, instead of nothing (#454).
- The module toolkit no longer logs a false error for each NPC without a description; it skips such an NPC, as it always did in effect (the AI fallback it tried to use never existed) (#218).
- During a level up, the command bar now shows the game is busy while it works on each answer, including updating your sheet after you approve (#76).
- In a fight, a roll you already made this turn is no longer asked for again when the DM retries its ruling: the game keeps the die you rolled (or the one it rolled for you) and rules from it, and that roll now shows in the round's record (#1111).
- When the game shows two Dungeon Master messages in a row, the first is no longer lost: both now reach the screen, in order (#1167).
- When the opening scene or the "welcome back" scene could not be finished because the AI provider failed, the game now ends it with one short in-character DM line, the same kind shown when a turn cannot be settled, instead of saying nothing or showing "None" (the terminal game also no longer shows "None" twice). When the web's manual startup recovery is refused because the provider account is out of funds or the key is rejected, it now names that problem instead of "Startup recovery failed (error)." (#1233).
- An old companion-memory file whose name doesn't match the companion exactly ("Kira" for "Scout Kira") is still skipped, but the error about it is now logged once instead of on every load (#1346).
- When other adventure work is busy just as the quest log is being saved, the game now waits for it instead of throwing away the freshly written quest log (#1108).
- If the game could not save one of your messages or the DM's replies to its on-screen history, that line no longer disappears when the page reconnects (for example after switching tabs on a phone); the server keeps it and writes it with the next line it saves, and the failed save is now logged (#1373).
- When a campaign's temporary effects cannot be upgraded to the new rules handling, the game now says why (for example two character sheets with the same name) once per session, and says so when a later turn's retry succeeds (#1128).
- The Thornwood Watch: asking to go to the West Tower now leads to the Forgotten Waystation, renamed "Forgotten Waystation at the West Tower", whose description now names the tower. Saved games keep the place names they were saved with (#1241).
- The DM's full instructions no longer tell it to resolve the damage of a first attack before a fight starts, which contradicted the rule it is checked against (an attack on a creature or NPC starts the fight, with that attack as the opening move). The everyday shortened instructions already said only the second. (#1384)
- In a fight, when you yield or flee (or an enemy does), that now holds: before, the next round put you back in the fight as if nothing had happened. The game also now keeps the record of who fled or surrendered, so the place remembers an enemy who gave up as surrendered rather than defeated. (#1110)
- A game folder left behind by an older version in the middle of an adventure update no longer has newer adventure files deleted or rolled back when the game starts; the leftover update record is just marked as finished (#1107).
- The rules check no longer sends back a DM turn just because a simple change, such as putting on armor you fetched, left out the optional list of sheet parts it touches; a change that touches several parts, such as drinking a healing potion, still needs that list (#1106).
- The Thornwood Watch: the finale now pays a set reward, fifty gold pieces for each member of the party from Ranger Marcus, and Ranger Elen's sudden departure for Harrow's Hollow happens when you report at the Rangers' Command Post, where she is recorded as gone. Saved games keep the plot text they were saved with (#1114).
- When the DM's reply orders its moves wrongly (for example, travel that is not the first step), the DM is now told what was wrong and asked once for a corrected reply, instead of being asked again blindly twice and then telling you the game state had changed when it had not; if the corrected reply is still wrong, the action fails safely with nothing from it applied. An unused "please rephrase" fallback was also removed. (#433)
- When an OpenAI account is out of credit and OpenAI reports `credit_balance_exhausted`, a turn now says so and how to fix it after the first failed call, instead of retrying five times and showing a generic error; this also applies when the error arrives with a 429, which the game no longer retries. When the scene check is refused for an account reason (out of credit, a rejected key, no model access), the turn now names that problem after one call instead of three calls and the "say that again" line; other scene-check failures keep that line (#1169, #1227).
- When you pick up an ordinary piece of gear the scene only describes, such as a torch left burning, the DM is now told to add it as the standard item, so it gets its real description and type instead of a plain note (#1274).
- When the DM's quest update is refused during a journey, the DM is now told once on the next turn, with what the quest still needs, so a story can move on instead of stalling with the quest silently unrecorded (#1122).
- An item saved with a negative count no longer makes every later change to your equipment fail; the game sets that item aside and the rest of your gear works as normal (#1490).
- The Thornwood Watch: asking to go to the East Tower now leads to Scout's Watch, renamed "Scout's Watch at the East Tower"; Trader's Rest only mentions the tower, and its overgrown bell is described at Scout's Watch as it is at the start of the adventure. Saved games keep the place names they were saved with (#1371).
- In a fight, when the AI sends back a turn plan the game has already refused once, the game now stops asking at once instead of re-asking until the turn's call limit: you see the same line as when a turn runs out of AI calls, nothing in your game is changed, and the turn is kept (#1251).
- An item you had used up, such as a drunk potion, no longer makes every later change to your equipment fail; equipping a dagger or dropping an item now works on that sheet, and the empty item is cleared away (#1197).
- In a fight, a companion's, an enemy's or your attack that names no target and no result no longer uses up an arrow (or anything else it would spend); the fight's AI is asked for the target and the result first (#1636).
- When a companion carries you to a new place while you are down, the travel narration no longer ends by asking what you do; it ends on your companions, the danger or the rescue, as other turns do while you are down (#1637).
- At the start of a fight, the DM's opening scene is now told who is only watching, so onlookers are described as standing by rather than as taking a side (#1486).
- A fight-opening draft from the DM that leaves out its list of monsters or of people is no longer turned back by the game's own format check; a missing list now counts as nobody of that kind, and the draft still goes to the usual review, which may still ask for a redraft (#1487).
- Onlookers at a fight are no longer narrated as if they were on your side: the combat narrator and the turn planner are now told they are only watching (#1483).
- When you attack someone with others standing around, the DM no longer drafts the onlookers as enemies or lists the person you attacked as a monster, so the fight starts on the first try more often instead of falling back after several attempts (#1477).
- A module you build now starts where its story begins, in the weather and mood the builder wrote for that opening, so its first game no longer waits for the AI to choose a starting place; a module built without them still asks, as before (#1478).
- When your whole party falls in a fight, the game pauses at once without first spending an AI call summarising an earlier round; that round is summarised later if the fight goes on (#1471).
- Beating someone who fought against you, a person rather than a monster, now earns experience from their challenge rating, as a monster does; one who yields or flees earns the same as one defeated (#1470).
- People who are not in your party can now be tended after a fight: the DM can heal or wake someone standing with you at 0 HP on their own character sheet, and onlookers the DM names at the start of a fight no longer need a character sheet made for them before anyone acts on them (#1469).
- After a short rest that left you hurt with a Hit Die unspent, the DM now knows you could still spend it and can mention it in the story; if you choose to, you roll it as usual and heal without resting again or losing more time (#1472).
- Longer fights no longer run out of AI calls: each of your combat turns, and the scene after the fight, now gets its own allowance, so a fight that lasts five rounds still ends with its after-fight narration (#1468).
- A new game in The Thornwood Watch or Keep of Doom now starts where the adventure begins, with its opening weather and mood, without waiting for the AI to choose a starting place: one AI call less while your adventure is set up.
- A Bless saved before the rules engine typed its die, in a saved game from an earlier version, now adds its 1d4 to attack rolls and saving throws again when the game loads; an old Guidance, whose chosen skill was never saved, is reported once instead of silently doing nothing, and an old effect saved with no duration is reported once and never becomes permanent (#1446).
- After a fight, experience goes only to you and your companions, not to someone who fought beside you for one fight; a newly met archer no longer seems to have fired arrows they never shot; and a fight's round summary lists someone knocked out as unconscious, not dead (#1458).
- Saves now keep the story-compression cache, so loading a save on a new install or after a reset no longer re-summarises every past location before the welcome back; a Load adds the save's entries without replacing newer ones, and older saves load as before (#1452).
- When you pick a fight with someone, the DM now marks them as fighting against you, so they count as your opponent: beating them ends the fight, they earn no share of the rewards, and how the fight left them is recorded at that place. Their attitude and whether they travel with you are still the DM's call (#1449).
- People standing around when a fight starts now appear in it as onlookers even before they have a character sheet, so you can attack, heal or help them; their sheet is made the first time anyone acts on them, and the DM's encounter updates in such fights no longer fail (#1447).
- A Barkskin saved before the rules engine knew its typed rule, in a saved game from an earlier version, now takes its armor class floor of 17 when the game loads, the same way an old Mage Armor already does (#1442).
- The DM can update a fight again when a bystander is watching, has joined against the party, or was caught by surprise; those fights' encounter updates were being rejected (#1456).
- Casting a spell again while it is still active now renews it: the new casting replaces the active one with its full effect and a fresh duration, instead of spending the slot and changing nothing (#1442).
- A trip inside a module is now told with the time it really took and the hour you really arrive: the travel narration reads both from the one arrival the game clock commits when the journey ends, so a 77 minute walk is no longer told as 58 and a noon arrival no longer as late morning (#1420).
- Barkskin keeps a character's armor class from falling below 17, decided by the rules engine after armor, shields and bonuses; it never lowers a higher armor class, and the sheet shows "Barkskin - AC Floor" when it applies (#1434).
- The turn checker no longer rejects a scene for including someone who is standing at the place (for example Caravan Guard Bex at Trader's Rest), so they are no longer dropped from the narration (#1453).
- A person the DM names directly in a fight is now matched to the person standing at that place, so if they turn on the party, how the fight left them is recorded there as well (#1415).
- A Mage Armor cast before the rules engine knew its typed rule, in a saved game, now counts again: at load the effect takes its typed rule (13 + Dexterity) once, and the sheet shows the armor class the engine derives; an effect already over is left for the clock to end (#1442).
- The session cost line now counts an AI answer that finished but was not used, for example the welcome back scene when you type before it arrives, and counts a request stopped part-way as possibly billed (#1435).
- When someone who joined a fight against the party is beaten, killed, flees or surrenders, the place's record now says so, and the DM is told after the fight who turned on the party and how it ended; what that means for them afterwards is left to the story (#1415).
- Mage Armor sets a character's base armor class to 13 + Dexterity while they wear no body armor, decided by the rules engine (a shield and other bonuses still add); it never stacks with Unarmored Defense or armor, and two characters with the same Mage Armor each keep their own (#1322).
- A level 3 Draconic Sorcerer's Draconic Resilience now counts: unarmored, their armor class is 10 plus their Dexterity and Charisma modifiers (a shield still adds), chosen by the rules engine against worn armor and Mage Armor, and the sheet names it "Draconic Resilience - Armor" (#1433).
- Headless mode now says when your action is queued for after a new game's opening scene, as the web game does (#1436).
- The narrator and the round summary no longer see a blank or a later status for a creature whose status was not recorded: they are told "alive", "unconscious", "down", "watching, not fighting" or "left the scene" from what the fight records, and an earlier blow is described by the hit points it left (#1415).
- A new player's first run reads better: Settings lists OpenAI (GPT-5 and newer) first as the recommended provider and shows "Loading provider..." instead of guessing Legacy; typing while the opening scene is being written no longer throws the scene away (your action runs right after it); the setup wizard's welcome line, its "Let's build your character together." line, the starting-gear notice and the reply to approving your character are now shown; and the adventure menu's wait says "Preparing your adventure choices" (#1422).
- Two party members whose sheets carry the same effect (for example a copied or restored character) no longer stop the rules engine for the whole party: each keeps their own effect and numbers, such as their armor class (#1408).
- A named person standing where a fight starts, or a companion travelling with you, is now in the fight as a bystander even when the scene left them out, so the turn rulings can see them; a group, a person with no character sheet, or one recorded dead is not added (#1425).
- The combat narrator now knows the hour outside, so a daytime fight in the open is no longer told "in the dark"; a cave or other dark place keeps its dark (#1423).
- A bystander you attack in a fight now joins it as a hostile: they take turns from the next round, the fight is not won while they stand, and they are not paid XP at its end; the turn ruling no longer refuses an attack on an ally or bystander (#1415).
- The travel narration now says how long the journey took by the game clock, so a trip the clock counts as 65 minutes is no longer told as 49 (#1420).
- When the whole party falls, the pause no longer says nothing was saved after the fall, which was untrue once you saved at the pause (#1423).
- The rules engine is now the public Firelight Engine v0.1.0 (github.com/MoonlightByte/firelight), shipped as `bin/firelight-apply`; `bin/nql-apply` is the same build under its old name (#1409).
- First run with your own OpenAI key is guided: saving a key checks it once with OpenAI (a free request) and says whether it was accepted, rejected, rate limited (with the wait), refused, out of credit or not reachable, and only a rejected key is not saved. New game and Load with no key open Settings on a short guide (where to get a key, where to paste it) and carry on afterwards. Settings says when there is no system keychain and the key is kept in user_settings.json. The first start creates config.py and keeps running. Every client that carries the OpenAI key now always talks to api.openai.com, whatever OPENAI_BASE_URL says (#1399).
- A known enemy attack that names a bystander who is only watching the fight is now refused with "not in the fight" and the fighting targets, instead of hitting the bystander (#1401).
- A character who flees or yields is shown to the narrator and the round summary as having left the fight, not as defeated, so a withdrawal is no longer told as a defeat or a death (#1404). A bystander watching the fight no longer loses, or is reported as spending, ammunition from an earlier fight when the fight ends (#1405).
- An enemy is no longer re-aimed at a bystander who is only watching the fight: an observer is not counted as an opponent, so after the player flees with no one else fighting the enemy defends without a model call (#1397).
- The web game shows what this play session has cost on your own OpenAI key: a header line such as "This session: 42 AI calls, about $0.19 for AI text", with this turn, the tokens and the disclaimer on hover, and the disclaimer once in Settings. Dollars are an estimate from the token usage OpenAI reports with each response, at the list prices in the model catalog, priced by the model the game asked for. Portraits and voice clips are counted but not priced, and a failed retry that may have been billed is counted without dollars. A local provider shows calls only. Load and Reset start the count over (#1388).

## [2026.10.24.1] - 2026-10-24

Combat, travel and character creation fixes from the October playtests, and a hard limit on model calls per turn.

### Fixed
- Loading a save no longer replays an attack you had declared before saving into a new fight (#1334).
- Character creation no longer offers a language and then refuses it, or asks again about a language you already chose (#1325).
- Character creation skips an unneeded model call when you have no saved characters, and your background's skills, tool and gear are kept as the background lists them (#1368).
- A potion drunk in a fight and a finished rest are now narrated as done, not as something about to happen (#1336, #1338).
- Travel time is now set by the game from the route, so the DM no longer redrafts a journey over the minutes (#1348).
- When a journey stops early at a place held by enemies, the narration no longer names or hints at who is waiting there; the encounter reveals them (#1351).
- The DM's map no longer marks monsters, traps or treasure at places, so narration cannot foreshadow what has not been found (#1359).
- Asking to go to a place the adventure does not have now gets one question naming places you have been, instead of a stalled turn (#1357).
- Loading a save where a solo character has fallen now goes straight to the defeat pause, with no narration of companions who are not there (#1335).
- A spell is checked against the slot or resource it uses before it is cast, so a cast can no longer be half applied (#1329).
- A failing AI provider is now retried a limited number of times and then reported in plain words; no game turn can make more than 24 model calls (#1342).
- An enemy whose only target fled earlier in the same combat window now defends without a model redraft; when other targets remain, the correction says the target left the fight instead of calling it down (#1379).
- A combat round summary is no longer rejected (and re-asked next round) when a no-roll action such as defend leaves its roll empty (#1378).
- When a fight's opening leaves out a watching NPC, the game's check now says so, so the NPC is added to the fight instead of dropped (#1377).
- An Unarmed Strike or other flat-damage attack now asks only for your d20 roll; the game applies the damage, with no damage roll (#1337, #1350).
- A fight with a watching NPC starts faster: the NPC is no longer listed in the turn order or rejected by the scene check (#1361).
- Playing alone beside a watching NPC, dropping to 0 HP now shows the party-defeat pause, and fleeing ends the fight as a withdrawal; only the people in the fight count as allies (#1354).
- Combat XP now goes only to the people who fought; an NPC who only watched is no longer paid. Fights saved before this update pay as before (#1339).
- Drinking a healing potion in a fight is now a bonus action the game resolves, and Ray of Frost is scored by the game, with a slow that lasts its set time and does not stack (#1331).

### Added
- The Load list marks automatic backups made before a save-format conversion (#1376).
- Level-up now grants the species spells and traits that arrive above level 1: the Elven Lineage and Fiendish Legacy spells at levels 3 and 5 (always prepared, once per Long Rest without a slot, with the lineage's spellcasting ability), and Draconic Flight and Large Form at level 5. They are read from the typed picks in the character's creation record; a character without one gets a note instead of a guess (#1292).
- A module can now author typed loot: items in `modules/<module>/module_items.json`, listed on a location as `lootItems`. The DM sees each listed item with how many remain, and a character takes one with acquireItem by its catalogId at no cost; each is taken at most as many times as authored, across the whole party. Every other item, invented ones included, is recorded exactly as before (P3a, Refs #193).
- In a fight, a character holding two Light melee weapons (a Shortsword and a Scimitar, two Daggers) can take the off-hand attack as a bonus action after an Attack action with one of them, as the SRD's Light property allows. The game asks the player's d20 and damage for it after the main swing and scores it, leaving out the ability modifier unless the character has the Two-Weapon Fighting style. Second Wind is no longer taken at full hit points, and a player's attack stating more swings than the character's Attack action makes is sent back to the combat model once, naming the off-hand attack. (Final playthrough F3, F4)
- In a fight, a character can now take a Bonus Action beside its Action in the same turn: a Fighter's Second Wind, or a Rogue's Cunning Action (Dash, Disengage or Hide). Which class features are Bonus Actions is now recorded in data/srd/progression.json for every Fighter and Rogue feature, each with the SRD sentence and page that says how it is used, and the combat model is offered only those. The Bonus Action is settled first, then the Action, so "I catch my breath with Second Wind, then dodge" now heals and dodges; before, the dodge was dropped.
- In a fight, after a character swings a weapon, the fight event now records the engine's view of that character's hands, and a carried weapon that fits a free hand in its default grip is drawn, so it is in hand for the next turn (NUM-B, Refs #193). The swing itself is never refused or changed. A thrown weapon, a stack such as eight javelins, a grip other than the default, or hands that are full is recorded but not drawn. When a weapon is drawn this way, the fight narration now says so ("draws the dagger and attacks"); nothing else about the hands reaches the narration (NUM-B2).
- At the start of a game, the adventure and character menus now understand a plain sentence such as "I'd like to play The Thornwood Watch, please"; a number or the exact listed name still works without a model call, and when the sentence is unclear the Dungeon Master asks which option you mean. The adventure menu also lists "Create a new adventure (module builder)" as its last option, which says the builder is coming soon and shows the menu again (Refs #1260).

### Changed
- Dwarven Toughness at level-up now comes only from the character's typed creation record. A character saved before creation records existed no longer gains the extra hit point per level. Every character saved before creation records existed, of any species, now shows a line at each level-up saying its species grants cannot be typed (owner ruling, #1292).
- A new character's sheet is now built by the game from the player's choices instead of being written by the creation model (D-CREATE-COST-5, Refs #1280 #1275 #193). During the interview the model records each choice as a typed choice: class, species and background, every skill, tool, spell, feat, language and starting-package pick, and the ability-score method with where each score goes. It also records the name, alignment, personality traits, ideals, bonds and flaws in the player's words. The game then builds every rules field of the level-1 sheet from the SRD data: proficiencies, saving throws, languages, spells, species traits, size, speed, darkvision, damage resistances (a Dwarf's poison resistance, a Dragonborn's ancestry resistance), hit points and armor class. A rule the data does not yet type is left off and listed as a data gap; it is never guessed from text. Once nothing is left to choose, the game shows the player the build summary rendered from that sheet, and that is the build the player approves. Random ability scores are rolled once by the game and kept for the whole interview, even across a restart; the player chooses where each one goes. A creation started before this update continues where it left off and asks again for any choice it has not recorded. The creation reviewer is now one call (T128, gpt-6-luna at low effort on OpenAI) that checks the recorded choices and the narration against the SRD text of the options on offer; it never rejects over alignment. Setting STARTUP_REVIEW_MODE to "whole" keeps the previous reviewer (T124) over the game-built sheet.
- On OpenAI the startup reviewer (T124) now runs on gpt-5.6-luna at low reasoning effort instead of gpt-5.6-terra, which was about 98% of a character creation's cost in two measured creations. In the measured headless Cleric creation the reviewer gave 11 reviews and rejected 3, each a real mistake in the draft, with no rejection for a missing rule and no reversed demand; its reviews averaged 4.9 s and took at most 7.0 s. The reviewer cost $0.093 and the whole creation $0.1097 at the owner's prices, against $1.34 and $1.36 on terra. gpt-6-luna at medium effort is the measured fallback: consistent in its creation at $0.102, with reviews averaging 44 s; at low effort it reversed its own demands at the final review and saved nothing. Other providers are unchanged. The model catalog also lists gpt-6-luna, gpt-6-sol, gpt-6.1-sol and gpt-5.2 at the owner's 2026-10-18 prices (D-CREATE-COST-2).
- The creation reviewer now receives each interview message as its own input item, in the same order and text, with the turn's proposal last, so a provider's prompt cache can reuse the interview from the previous review (D-CREATE-COST-1). In measured creations it cached only its 1,513-token system prompt of 33,000-71,000 prompt tokens per review. The review prompt and its rules are unchanged; the payload's `interview` field now names the preceding items instead of carrying the list.
- A party companion is now named by its occupant id, the id of its person in the rules engine (P-B, Refs #193). `updatePartyNPCs` add takes the person's id from the location's occupants, or "new" for someone not listed, and remove takes the id the DM Note shows beside the companion; the game never matches a companion by name, so two people with the same name can no longer be joined or parted by mistake. A companion saved before ids shows as [slot n] and leaves by that slot; the DM Note also lists joined people no companion row carries, so a slot companion can be linked to their person when they leave. An updatePartyTracker that writes partyNPCs is refused and the DM answers again, occupant actions refuse a companion's id, and a staged travel receipt saved before ids is worked out from its rosters once and applied. No saved roster is rewritten.
- A new character now starts with exactly the gold and gear of the starting packages the player chose (final playthrough F1, Refs #193). The character wizard names the class, the background and each package pick as typed keys (a holy symbol, an instrument or a gaming set is its own pick), and the rules engine adds the two packages' gold and creates every item, gear both packages list merged into one row. A Soldier who took the 50 GP with Fighter package B now starts with 61 gold and no extra Dice Set; before, the wizard wrote 64. A busy rules engine is waited for; if it cannot run, the character is saved without gold or starting gear and the player is told so. The welcome line now says the gold: "You start with N gold" for a new character, "You have N gold" for an existing one.
- On a short rest, the DM now names the characters who spend hit dice by the engine id shown beside each name in Party stats (for example `char:bram-holloway`), not by their name (D-KW-12, Refs #1239 #1118 #193). The game no longer matches a name the DM wrote against the character sheets, so a shortened, misspelled or differently capitalised name can never pick the wrong sheet; an unknown id is refused before any die is rolled, with the resting ids listed so the DM can restate the rest.
- Extra ammunition written into a character's equipment is now handled by the rules engine (keyword validation V1, Refs #855 #193). For each equipment row typed as ammunition, the sheet validator's model only says whether it is extra stock, the same stock the ammunition section already counts (for example starting arrows written twice at creation), or an item to keep; the engine then removes the row and, for extra stock, adds the row's own typed quantity to the matching ammunition. Coins are no longer pulled out of equipment by guessing from item names: gold reaches the purse only through a typed currency change.
- When the sheet validator fixes item types, it now names each equipment row by its position and changes only that row (keyword validation V2, Refs #855 #193). A character carrying two items with the same name (two Holy Symbols) no longer fails every inventory check; and the check runs only for rows whose type is missing from the schema or newly written as miscellaneous, not for items picked by words in their names.
- The armor check before a sheet update now looks at every equipment row that is typed as armor or carries an armor field, and at nothing else (keyword validation V3, Refs #855 #193). A row such as "Chain Mail" typed as equipment with an impossible Dexterity limit is now caught and repaired instead of blocking every later update of that character. The repair names the row it fixes, so two armor pieces with the same name no longer fail it. Class features, traits and feats are no longer sent to it: armor class is computed by the rules engine after every update.
- Class features are matched to the SRD class tables by their whole name (keyword validation V4, Refs #855 #193). Level-up now adds each Mystic Arcanum (levels 13, 15 and 17 no longer counted as the level 11 one), and a held "Magic Initiate (Cleric)" no longer hides the repeatable Magic Initiate feat. An older sheet whose features carry decorated names such as "Channel Divinity (2/rest)" is named once: when a use pool or the subclass cannot be found, one short model request matches each such feature to an SRD feature of its class (or to none), the answer is checked and saved on the sheet as srd_name, and the sheet is never asked again. The class table's own rows such as "Action Surge (one use)" keep their use pools.
- In a campaign that has not moved to the new effects system, old temporary effects are no longer re-sorted by a model when their text contains words such as "damage" or "wound" (keyword validation V5, Refs #855 #1128). They stay where they are until the campaign migrates; the re-sort had never run on a real save.
- A class feature no longer gets a use counter from phrases in its description such as "once per long rest" or "charges" (keyword validation V6, Refs #855 #704). Use pools come from the SRD class tables, which already size every class feature; no saved character changes.
- Removed two unused pieces of validation code (keyword validation DS-1 and DS-3, Refs #855): `core/ai/ultra_compressor.py`, which nothing imported, and the old combined armor, inventory and ammunition validation request, which no update path called. No gameplay change.
- Removed the unused storage suggestion helper (get_storage_suggestions / suggest_storage_actions in core/managers/storage_processor.py). Nothing called it; it chose suggestion text from words in the location name. No gameplay change.
- Short-rest hit dice are now rolled by the rules engine, not by Python (kw 7b-host). The player is asked for each of their own hit dice and can type the number they rolled or press Enter to let the game roll; companions' hit dice are always rolled by the game. The receipt shows each die and says when the game rolled it. If a companion cannot spend their hit dice, the player's healing still applies and the rest message names the companion. The rules engine is updated to 83eb8b2.
- Combat no longer caps a monster's Multiattack at 8 swings: the typed swing count on the stat block stands (owner ruling, MA-4, Refs #193). When a typed swing list names an attack the monster does not have, combat now logs a warning instead of silently ignoring the list, and then uses the monster's attack count as before.
- Story-first creatures can now have Multiattack (MA-3, Refs #193). Before, any creature with a Multiattack was refused. Now its typed swing list, `multiattackSequence`, is required with it and must name the creature's own attacks; combat plays exactly that list. The monster builder and story-first use the same check, which lives with combat's attack rules.
- A newly built monster that has Multiattack now also gets its typed swing list, `multiattackSequence` (for example two Claw swings and one Bite), and combat plays exactly that list (MA-2, Refs #193). If the model leaves the list out, or names an attack the monster does not have, it is asked again. Monsters built before keep their current two-swing default.
- The monster stat-block schema now declares an optional typed Multiattack, `multiattackSequence`: the swings one Attack action makes, in order, each naming one of the monster's own attacks with a count of 1 or more (MA-1, Refs #193). Combat already reads this field; nothing writes it yet, and existing monsters are unchanged.
- The sheet-update model is asked to copy an item's `nql_id` for any item already on the sheet, not only when two rows share a name. Its hit dice rule now says the rules engine keeps hit dice and never to write them (it said hit dice were not tracked, against the rest rule added with the hit dice pool).
- When a new module's plot title or main objective is written, the game no longer refuses a value just because its whole text is "none", "null" or "n/a" (a plot titled "None" was refused, and after two refusals the plot failed). A reply that is JSON null is still refused and the model is asked again, as for module text fields since GEN-12 (Refs #193).
- When a new module's location is missing a descriptive field even after the model is asked again for just that field, the field is now left empty instead of holding the sentence "To be detailed by the module doctor." (#855). No module doctor exists; the DM narrates the missing detail in play from the location's name, area and surroundings.
- Removed `core/generators/story_first/module_doctor.py`, an unused repair stage (#855). Nothing imported it, and its own description said no repair was implemented; module building is unchanged.
- Hit dice are now tracked. Each character has as many hit dice as their level, of their class's size, kept by the rules engine and shown on the sheet as hitDice. A short rest spends them, and a spend with too few left is refused with how many remain. A long rest restores all of them. An older save starts with all its hit dice. Before, nothing was tracked, so every short rest could spend up to the character's level again.
- Equipping one item of a stack now puts one in hand and keeps the rest carried (#1135). "I draw one of my daggers" splits one Dagger off a pair and equips it, so the sheet, later DM turns and combat agree with the narration. Putting it away folds it back into the carried stack. Before, the whole stack stayed carried while the story said it was drawn. When several sheet rows share a name (one worn, one carried), a change to one of them is matched by its item id first, then by whether it is worn; a change that does not say which row is sent back to the character updater to name it. A draw with no free hand is refused by the rules engine and the DM hears it the same turn.
- Documented why converting an old saved game still matches monster group names loosely ("Shadows" matches "Shadow"): the owner kept it as an exception for that one-time conversion (#855). No behavior change.
- The module toolkit's monster and media asset lists take each monster's whole name from the module's location data (#855). An old-style text entry such as "1 Tainted Naiad (leader)", which the location format no longer allows and no bundled module has, is no longer cut into a name.
- Removed the last unused step of the old step-by-step character wizard, the separate character-name prompt (#855). Character names are chosen in the character creation interview.
- Removed an unused fallback that guessed a companion's first name by skipping title words such as "Scout" or "Captain" when the name service failed (#855). The code that would call it is not reachable today; when it returns, it keeps the companion's exact name instead.
- When module building matches an NPC name in an area file to its registered NPC, a name that was never registered now stays exactly as written. It is no longer renamed to whichever NPC has the same name without its bracketed tag ("Guard (South Gate)" no longer becomes "Guard"). Every name the builder registers resolves as before (Refs #193).
- Module building no longer folds NPCs whose names differ only by a tag in brackets into one person: "Guard (North Gate)" and "Guard (South Gate)" stay two NPCs and keep their names in the module files. Two names for the same person ("Elder Mirna Harrow (village elder)" and "Elder Mirna Harrow") are still merged by the NPC roster check. Two different names that would share a file key ("Mira-Lee" and "Mira Lee") no longer overwrite each other (Refs #193).
- Story-first module generation no longer refuses the DM-guidance pass because the text lacks the exact words "never instantiate both" or "level N". The model now lists, as data, each character who is both an NPC and a creature (with when to switch between them) and one roster note per party level at the climax; code checks that every such character and every level is covered, then writes those notes into the DM instructions (Refs #193).
- Story-first module generation no longer fails a finished build because location or plot text contains a word shaped like a plot id (for example "PP999" or "SQ042"), and the module doctor no longer rewrites such words in location text. Plot progress in play still uses the typed plot point id, which the engine checks, and lock/key notes are still reported (Refs #193).
- Story-first module generation no longer refuses a creature because its name ends in "s" (for example "Warden of the Gates" or "Hound of Tindalos"). A location's creature must still use the exact name of a creature in the outline, and how many appear is still set by the typed quantity (Refs #193).
- Story-first module generation no longer guesses scene size or creature needs by matching words in the story text. The model now marks each story beat and each location with a scene scale (area-wide, site, confined, or unclassified), and marks whether a creature needs to move underwater or sense by vibration. A large scene placed in a confined room, or a creature that needs what the monster format cannot hold, is still sent back for a fix (Refs #193).
- Story-first module generation no longer refuses an outline, or a batch of locations, because a name contains a word from a fixed list of overused names ("ember", "forge", "elara", "vane" and others). The outline prompt still asks the model to avoid them, and the location-name and DM-note examples the model can be shown no longer use "Ember" or "forge" (Refs #193).
- Story-first module creatures now carry their fly, swim, burrow and climb speeds as numbers (an optional "alternateSpeeds" in the monster file), and a creature with walking speed 0 counts as able to move only when one of those is above 0. Before, the game searched the creature's special-ability text for phrases like "fly 30 ft." to decide whether it could move (Refs #193).
- When a new module's text fields are written, the game no longer refuses a value just because its whole text is "none", "null" or "n/a" (a module named "None" was refused). A reply that is JSON null is still refused by the field's type, and the model is asked again (Refs #193).
- Removed an unused model call for area descriptions (T024) and its registry entry. Nothing had called it since July 2025; new areas get their name and description from one typed call, which is unchanged (Refs #193).
- When a new module's NPCs that appear in several areas are checked for consistency, the model now gets the module's whole plot (every plot point with its description) and decides itself which plot points concern each NPC. Before, a plot point was shown only when it contained the NPC's full name, so a plot point naming the NPC by first name or title was left out, and plot descriptions were never shown (Refs #193).
- A new module no longer merges every NPC whose name contains "Abbot Liran" into one person by a name fixed in code. Before, an NPC such as "Novice Torvin, pupil of Abbot Liran" became the abbot. Variant names of one person, such as "Spirit of Abbot Liran" and "Specter of Abbot Liran", are now merged by the model's duplicate check over the module's whole NPC list (Refs #193).
- Magic Initiate's free level 1 cast gets its use pool only under the feat names the SRD data gives: "Magic Initiate" and "Magic Initiate (Cleric)", "(Druid)" or "(Wizard)", built from the feat's Spell List choice in `data/srd/choices.json`. A feat name is no longer cut at its first " (" to find the pool, so a name such as "Magic Initiate (Bard)" no longer gets one (#932, #855).
- When the DM buys or hands out gear under a name the SRD catalog does not have, the refusal now lists every catalog item of the kind the DM names in the new `kind` field (weapon, armor, ammunition, equipment, consumable, miscellaneous) first and then the rest of the catalog by kind, instead of up to six names picked because they shared a word with the DM's text (#551, #855).
- A temporary effect the game tracks (such as Mage Armor) now gets a random id when it is created. The id used to be a digest of the DM's wording of the change, so the id depended on prose (#855). Nothing else changes: casting the same effect again still replaces it by name, removing an effect by its id works as before, and ids already stored on character sheets are kept.
- When a new module's NPCs are checked for duplicates, the model now sees the whole NPC list (names, roles, factions, descriptions and where each appears) in one request and says which records are the same person, using names exactly as listed. Before, the model was asked only about pairs where one name contained the other, one request per pair, so variants such as "Spirit of Abbot Liran" and "Specter of Abbot Liran" were never compared. A reply naming an NPC not on the list, or one NPC in two groups, is refused and nothing is merged (Refs #193).
- On a short rest, the hit dice the DM spends are matched to a character only by full name (#855). A first name alone, such as "Scout" for "Scout Kira", no longer picks a character. When a name matches no one, the rest is refused as before, and the message the DM gets back now lists the resting characters' full names so it can state the rest again.
- When a new module's main plot is written, the model now gets the written guidance for its objective, villain and plot stages (format, examples, and the fields each stage needs). The guidance existed but was filed under names the generator never looked up, so the model never saw it (Refs #193).
- Storing or taking items now goes to the container the storage model names by its id, or by its exact name at that place (#855). The game no longer guesses a container: before, a request that named none went to the first container whose type contained the requested type, or else to the first container at the place, so "put my rope in a new barrel" next to a lockbox filled the lockbox. Now a store that names no existing container makes a new one. A take that names none goes back to the storage model with the list of containers at the place. The storage model is told to give the container's id, and its example of storing into an existing chest now does.
- A DM check or save now names the engine's stat id for the roll (`"stat": "skill:athletics"`, `"save:wisdom"`, `"check:strength"`, `"initiative"`) instead of a phrase the game took apart by its last words ("wisdom save", "athletics check"). The game no longer guesses the stat from wording; an id outside the list is not rolled and the DM is told the valid ids (#503, #855).
- New module locations now keep skill checks in the SRD 5.2.1 form the model writes, such as "Wisdom (Perception) DC 13: ...". Before, the game rewrote that text to "Perception DC 13: ..." in the module file, and the location schemas and the generation prompt refused the SRD form. The short forms ("Perception DC 13:", "Wisdom DC 14:") stay valid (Refs #193).
- A new module's main villain is now placed in the final location under a name the model gives in its own field, checked for status words like any new name, instead of under the whole villain description. Before, a description such as "Rurik Emberstone, leader of the Ember Enclave" became the NPC's name (and a second copy when the villain was already placed by name), and a description longer than 18 words or 120 characters left the villain out entirely. The name field is optional in the module schema, so module data written before it stays valid (Refs #193).
- When a new module's plot hooks are tied to its plot, the model now lists the plot points and side quests each location's hooks lead to in a separate list, and the game checks that list against the quests the rules engine holds for the module. The hook text itself is no longer searched for IDs such as "PP001". Before, an ID-shaped word in a hook, or a hook pointing at a plot point in another area, made the game drop every hook update for that area (Refs #193).
- A new module's areas now get their area type, climate and terrain from the model that writes the module's regions, instead of from code. Before, code guessed the area type from words in the region's name and description ("the ruins under the town" became a dungeon), drew a wilderness area's climate and terrain at random (a forest could come out as desert), and then rewrote some of those draws when the area's name held words such as "emerald" or "winter". The three fields are optional in the module schema, so module data written before them stays valid; a new module's regions must carry them, and a reply without them is asked for again (Refs #193).
- A new module's plot themes are no longer refused for having fewer than three words or more than three comma-separated goals. The themes are the model's own text and are only passed on to later prompts, so code now checks only that they are there. Before, a short theme such as "save Brindle" made the model try three times and then stopped the module from being built (Refs #193).
- The DM and the combat models now get the player's words exactly as typed (#855). The game no longer matches the player's words against the inventory and appends "[Inventory Context: ...]" notes about the items it guesses were meant. Those guesses were often wrong: "tuck it into my pack" attached the Scholar's Pack, "use my Arcane Recovery" attached the Arcane Focus, and a Magic Missile in a fight attached a cloak clasp. The notes also repeated item descriptions that could be out of date. The party sheets the DM and the combat models already see now mark each equipped item with "[equipped]", which the notes used to say. Both matcher modules are removed (one was no longer used). Games saved earlier keep their old notes in the history, and the game still ignores them when it reads a player's words back.
- When the DM starts a new module, the game no longer pulls the module's name, level range and other settings out of the DM's description by matching labels such as "Level Range:" in the text. The model that reads the description (T030) now always turns it into the settings, and is told to keep any value the description states with its label. Before, a sentence like "the level range: whatever the party can handle", or a label at the end of the description followed by more story, stopped the module from being built. Typed settings from the module toolkit work as before (Refs #193).
- Removed module-publication code nothing called (an old publish entry point, its boolean wrapper and an unused orphan-module cleanup with its helpers, about 440 lines); module publication at startup works as before (#610).
- Code-issued combat roll requests now store their phase beside the die, so the die check no longer reads the request's wording (#1008).
- The turn validator now also names which of its rules a rejected DM answer broke, from a fixed list written to the validation diagnostics only, so rejections can be counted by rule; verdicts and the feedback the DM sees are unchanged.
- The game's OpenAI model profiles now name `gpt-6-luna` in place of `gpt-5.6-luna`, so the 84 tasks on luna, the main DM response included, move together with the same reasoning efforts; the five tasks on other models are unchanged. `gpt-6-luna` lists $0.10 input and $0.50 output per million tokens, against $0.20 and $1.20.
- At startup the game no longer builds companion memories by matching keywords in the journal (#855). For an older game opened for the first time, that build set each companion's starting relationship with the player from those matches. Companion memory now comes only from the episodic memory upgrade, which reads the same journal. Memory files a game already has are kept and read as before.
- The Thornwood Watch's Bandit Stronghold keeps every fight closed (#852). An alarm brings the whole camp into the fight from its first round instead of the warriors arriving two rounds later. A quiet fight out at the lookout posts stays as it started, and a loud one wakes the camp, which comes out together as a new fight. The DM is told to suggest picking the bandits off one at a time, and Bandit Captain Gorvek is back to 27 HP. The DM prompts now say that responders are in a fight from its start and nobody joins a fight already under way.
- Simplified the end of a location move in the action handler: removed three checks that could never fail (the move's transition record always exists at that point), joined three back-to-back blocks with the same condition into one, and deleted stray comments after a return. No behavior change (#773 follow-up).
- Removed `core/ai/conversation_compression.py`, a module that could not be imported (it imported two modules missing from the repository) and that nothing used. The README's compression section now names the live `utils/compression/conversation_compressor_parallel.py`, and `model_config.py` for the `COMPRESSION_ENABLED` switch (#811).
- Unused summary code in `core/ai/cumulative_summary.py`, seven functions left from an older summary pipeline that nothing called, was removed, and the registered source lines of its two remaining AI calls (T018, T019) were corrected (#798). Gameplay, summaries and saves are unchanged.
- Removed two unreachable code paths (#444). The DM-response validator in main.py no longer has a branch that normalized a draft itself: its only caller always passes the draft already normalized, and now has to. `core/validation/dm_response_validator.py` no longer has its own createEncounter shape check, a second copy of the live check in `core/combat/scene.py` that no game code ran. No game behaviour changes.
- Removed `updates/update_party_tracker.py`, a module that nothing called: it read a `party` list and an armor/weapons/other equipment shape that no party tracker or character sheet has used for a long time, so any call would have failed. Its unused import in `core/managers/combat_manager.py` and the lines naming it in `module_debugger.py` and `ARCHITECTURE.md` went with it (#470).
- Removed `merge_updates` from `core/managers/combat_manager.py`, a helper that nothing called; had anything called it, it would have replaced a character's whole equipment list with the update's list instead of changing single items (#471).
- Removed `update_json_schema` from `core/managers/combat_manager.py`, a deprecated function that nothing called; it only logged a warning and returned its input unchanged (#1002).
- Combat narration is no longer checked by keyword and regex rules before the player sees it (D-KW-4). The model's narration of the committed turn is shown as written; the check that rejected it for words such as a round number, "rolls 3" or "wounded" next to a creature at full health, and retried or replaced it with the fallback line, is removed. Empty, unparsable or wrongly ordered narration is still retried and still falls back after the same limit.
- In a fight, a spell effect's duration no longer comes from reading the effect's name: an effect named with an added slot level, such as "Aid (2nd-level)", gets the spell's rules duration from the spell the cast names, and only an effect named exactly as an attached spell is matched by its name (D-KW-7).
- In a fight, when the DM asks for a roll, the game no longer reads the player's answer or the request's wording for dice names to send the answer back ("That die does not match this action..."): the answer goes to the DM as the player wrote it. The game's own attack and damage roll prompts still check the numbers typed there (D-KW-2).
- In a fight, the dice a player gives for a roll the DM asked for now reach the game as typed numbers: a face the die cannot show (a 25 on a d20) is asked for again, and the player's own saving throw is scored by the rules engine from the d20 the player rolled, where the game used to roll that save itself (D-KW-8).
- In a fight, the DM's question about a weapon is checked against the weapon it names (weaponName) and the player's sheet, not by spotting weapon words in the player's sentence: "I swing the bandit's axe I grabbed" is no longer refused, and a weapon the sheet does not list is sent back to the DM. A save the DM asks the player to roll names who is saving (saverId), so the player is never asked for an enemy's save however the request is worded (D-KW-7).
- In a fight resumed from a save made before the typed combat system, older history messages are no longer cut apart at words such as "Player: " or "Dungeon Master Note:", so a player who types those words no longer changes what the DM is shown; and whose turn it is comes from the initiative tracker line that names that creature exactly, so a player named Kira is no longer taken for Kiran.
- In combat, a saving throw the DM declares must name one of the six abilities (or its three-letter code); any other save type is sent back to the DM to correct instead of being scored, and save proficiency and save bonuses are matched by the whole ability name, so a save typed "dex" now gets its Dexterity save bonuses.
- In a fight resumed from a save made before the typed combat system, an NPC's memory of the player's last action now comes from the player's own words stored with the turn, so a player who types "System combat continuation:" is no longer skipped and the game's rule notes are no longer included as the player's words.
- In a fight resumed from a save made before the typed combat system, the initiative tracker no longer reads "Round:" from the player's typed words to choose which recent messages it looks at, and it no longer throws away a tracker just because "(npc)" or "(player)" appears in a line's status text or in a creature's own name.
- Combat history compression now finds each round from the round the game records on its own messages, so a player who types "COMBAT ROUND 3" or "combat_round: 2" no longer changes which messages are summarised; turn messages saved before this update are kept in full instead of summarised.
- Rule names are no longer picked out of the player's words (D-KW-5). The DM and legacy combat no longer get an "[SRD CONTEXT]" block for a spell the player happens to name. The tactical combat model no longer gets word-matched spell and rule references or guessed "capability candidates" (including fuzzy matches such as "the crossbow bandit" offering the player's Light Crossbow): it already receives every listed spell with its SRD guidance and every owned capability from the sheet. A listed spell such as Mage Armor now keeps its fixed SRD duration even when the player's words don't name it.
- A player's save is now scored at the DC the DM asked when it asked for the roll, rather than whatever DC the next ruling wrote (a ruling of DC 0 had been scored against 10). A class-feature heal's limit now follows the use it spends: a Channel Divinity heal must be Preserve Life (for a Life cleric) or Divine Spark, which now heals one other creature by its SRD formula (1d8 + Wisdom modifier, more dice at higher levels) instead of any amount, and the combat model names the option it uses.
- Combat no longer rewrites older combat messages before sending them to the DM: the separate compression call (T017), which shortened older turns and replaced the opening of the fight with a fixed line (naming sahuagin when the opening mentioned them), is removed, so the DM sees the fight's messages as they were saved.
- The DM, and the check that reviews its replies, now get the SRD rules text for every spell on each player character's sheet on every turn (follow-up to D-KW-5): duration, concentration, the sheet's spell slots and the spell's effect. It comes from the sheet, never from the player's words, and replaces the old block that was sent only when the player happened to name a spell. Without it, a Mage Armor cast was recorded as needing concentration, which it does not.

### Fixed
- Travel to another adventure now accepts only the adventure's folder name (Keep_of_Doom, not "Keep of Doom"). A display name is refused and the DM is given the valid names to retry with, so the saved game always records an adventure it can resume (#1287).
- A new character whose story text holds an em dash, curly quotes or similar typography now saves on the first try; setup no longer reports an existing character and hands the build back. The text is stored in the plain form the game reads back (an em dash becomes "--"), for headless seeds too (#1288).
- A new game started over another adventure's save (for example after its character file went missing) no longer inherits that game's date, events, active fight, companions, quests or weather; its party tracker starts empty, as after Reset. Resuming the same adventure keeps everything (#1283).
- A new game started over another installed adventure's save now runs the full Reset first, right after the adventure is chosen: the old game is backed up, and its conversation, world record, journal and saved characters no longer carry into the new game. In the browser, the old game's lines leave the log. A paused character interview continues where it stopped; resuming the same adventure is untouched (#1285).
- Choosing a new game's starting location no longer retries without end when the AI keeps naming a place that isn't in the adventure, and each retry no longer re-sends the whole adventure. After four rejected answers the game starts where the story starts and says so (#1270).
- The Character panel and the character sheet now list your character's languages (#1276).
- While the game waits on the AI, the line above the input now says what it is waiting for and for how long (for example "Setting up your character (3 min 25 s): OpenAI is working"), shows a retry and its countdown, and after a minute says your turn is safe and need not be sent again. Before, a long call showed only a fixed phrase such as "Your deeds leave their mark…" (#1271).
- Resuming a character interview no longer adds a second copy of the creation guide's instructions and its task record to the interview, which made every later creation request about 16,500 tokens larger (#1277).
- During character creation, the reviewer no longer makes the guide take back true rules: the creation reference both read now states what each Divine Order and Primal Order option gives (Protector: Heavy armor training and Martial weapons; Thaumaturge: an extra cantrip and a bonus to Arcana and Religion checks), the armor table with each armor's category (a Chain Shirt is medium armor), that a cantrip is cast without a spell slot, and that every character knows Common plus two standard languages, quoted from SRD 5.2.1 with their pages (D-CREATE-REF-1). The rules themselves are unchanged; an interview already in progress keeps the reference it started with.
- When the game cannot get an answer from the AI provider while you set up a new game (for example when the provider key cannot be read), it now tries a few times with a growing pause, then says so in one plain line and waits: your next message tries again, and your setup choices are kept. Before, it retried about once a second forever and sent a longer request each time (Refs #1267).
- A returning player who picks their character at the start of a game no longer crashes the game with "A different character already exists" (#1263). Every sheet update leaves a timestamped backup copy beside the sheet, and the character menu listed that copy: the oldest one sorts first, so the menu offered it instead of the current sheet and saving it was refused. The menu now skips the backup copies the game writes, by their exact file-name pattern, so a character whose own name contains "backup" is still listed.
- A new fight's monster now gets its stats from the creature it really is, never from the name the DM writes: the group the DM names from the location's occupants keeps its own stat block ("Rodents of Unusual Size" from the Giant Rat group are giant rats), a standard creature can be named by its key from the bestiary list the DM is shown, and any other creature is a new kind whose stats are generated from the DM's own name and description, so the DM can always bring in a creature nobody has seen before. Before, a name that matched an existing stat block's file reused it, so a new "Wolf" in a later campaign could load an old one's stats. (#293)
- A fight starts again when the DM names the player by the id the party line shows ("char:bram-holloway"): the combat builder takes the party member whose engine id that is, and a name still works as before. Before, it looked for a character file named after the id, found none, and the fight did not start. (#1258)
- On a short rest, a character no longer spends a hit die that is certain to heal nothing (Refs #1239 #193). Every hit die heals at least 1, so a character at full hit points spends none, and a character who names more dice than the hit points they are missing spends at most that many. The rest itself still goes ahead, the dice kept are not used up, and the DM is told at once so the story can say which die is kept and why. A die rolled while hit points are still missing can still top a character up and heal less than it rolled.
- In a fight, the combat model now names the attack or save ability it uses by the row's place in the list the game sent it (rowRef, returned as abilityRow); the name it writes is only shown to players and the narrator (D-KW-12, D-HC-5). A near-miss name no longer costs a correction, a row that changed since it was sent is corrected instead of used, and the Off-hand Attack, the player's code-scored swings and shots, and a monster's Web or breath weapon are found the same way.
- When the game asks for an attack or damage roll you can answer the way you would at a table, ask a question first, or change your plan before the roll; a number the die cannot show is asked again by the DM in its own words (#1118, Refs #193). A line that is not a plain number ("A four, terrible.", "Can you roll it for me?") is now read by a small model call (T126) that only says what the line means for the roll: the numbers you rolled, a request to roll for you, a change of plan, or something else; the game then scores the swing as before. The dice are shown as a game note ("Shortsword attack on Bandit 2: 1d20") beside the DM's own words, and a roll the game makes for you is shown once as "Game roll for your Shortsword attack: 14 on 1d20."; the code-written "type roll and the game rolls" lines are gone. At the off-hand attack the dice stay open and the DM answers your line.
- In a fight, when the DM asks for a roll you can ask it to roll for you in your own words, and the game rolls (#1118, Refs #193). The game rolls the dice the DM asked for once, shows them to you as a game note ("Game roll for the DM's request (healing): 7 on the d10."), and the DM rules with them. The DM's request now offers to roll in its own words, so the game no longer adds "Type the result, or type roll and the game rolls." after it; typing just "roll" still works. Answering a new request with the same words as before (two "roll"s in one turn) now counts as its own answer instead of being dropped.
- In a fight, a player's plain bow, crossbow or sling shot with one listed weapon is now rolled and scored by the game like a melee swing: the game asks for the attack and damage dice and spends one piece of the weapon's own typed ammunition (D-HC-1). A shot with none of that ammunition left is refused, so the DM asks what the player does instead. Before, the DM ruled the shot and the arrow was spent by its name.
- In a fight, a player's attack that the combat model rules with neither a hit nor a miss is sent back to the model to state the outcome from the player's rolls, or to ask for the next roll. Before, it resolved as nothing, and an arrow could be spent for no shot. The check that already did this for companions and enemies (#839) now covers the player too (D-HC-2).
- In a fight, a hit whose damage the player rolled is no longer lost when the combat model writes the player's number under the wrong roll. The check on the player's dice (#1172) now accepts the hit when the numbers fit and only the label was wrong; when it does send the ruling back, it tells the model to keep the hit, asks once more if the model drops it, and otherwise keeps the model's own earlier hit, rather than applying the damage to no one (a javelin hit for 8 had left an Awakened Shrub untouched).
- Removed the old companion-memory system in core/memories (emotional vectors, action parsers, memory gravity and crystallizers). Nothing in the game could reach it; initialize_memories stays (#855).
- Companion memories take their witnesses only from the turn notes the game writes. A DM narration that quoted "Party NPCs: Cira, ..." could add Cira as a witness (#855).
- The turn at the end of a campaign, whose note carries the prompt for creating the next module, is marked by the game itself, and that mark sends it to the full model. A player message containing the opening words of that prompt used to do the same (#855).
- Which companions witnessed a stretch of play, for their memories, is read only from the party list the game writes into each turn, never from the player's words. A player line such as "Party NPCs: Cira" could add Cira as a witness, because stored turns keep only their date line (#855).
- When recent play is turned into a companion's memory, the scene passed on holds only the player's own words and the DM's narration. The inventory note attached to a turn and, in fights, the game's own combat-setup instruction are no longer passed on as things the player said; a narration that mentions the words "location summary" is no longer dropped; and the game's own summaries, including the short per-place summary, are left out (#855).
- Whether a companion can speak is decided from the exact status and condition on its sheet, not by looking for the words "dead", "defeated" or "unconscious" inside them. Every status and condition the sheets use gives the same answer as before (#855).
- The chronicle count in the compression log and its summary file counts the chronicles themselves; a DM narration that quoted the chronicle tag used to be counted as one (#855).
- The compressed character sheet the DM sees shows each item's name as written, brackets included. Names used to lose their brackets unless they held a "+1"-style bonus, so Sister Maren's "Book (prayers)" was shown as "Book" (#855).
- A player line that happens to start with "Error Note:" is no longer skipped by the companions as if it were one of the game's own correction notes, and words in a player's line that look like the game's party list no longer decide whether a companion saw that turn. The game's own correction notes in older saves are still recognized and left out, as before (#855).
- After the player submits dice for a check, the game's own request to narrate the result ("Continue with the outcome of my submitted check.") is no longer saved as the player's words. Companions now pair the result with what the player actually did, companion memory recall is not run on that line, and summaries no longer quote it as the player speaking. The Dungeon Master is sent the same text as before (#855).
- The party panel's list of people at your location no longer hides someone because their name is part of a party member's name (#855). With Wren Ashby in the party, an innkeeper named "Ash" was missing from the list. Only the party members themselves are left out.
- Character creation now checks that a background's Origin feat is the exact one the rules give it (#855). An Acolyte must list "Magic Initiate (Cleric)"; before, "Magic Initiate (Wizard)" also passed, because the check compared only the part of the name before the parenthesis.
- When the image service refuses a scene picture, the game now asks the model for a safer description and uses it only when the model returns one in the expected form (#855). If it does not, you see "The image could not be made" instead of a second attempt built by swapping words like "cult" or "gore" from a fixed list. Other image errors are no longer retried as if they were refusals.
- A new character's armor class is now set and checked only by the rules engine (#855). A second check that knew twelve short armor names is removed; it skipped any species trait mentioning "natural armor" and any item with "+1" in its name. Instead, character creation now asks for a correction when the hero wears armor the engine does not recognise, such as "Studded Leather" instead of "Studded Leather Armor". Before, that armor class was kept as written, even when it was wrong. An item named "Land Vehicles" or "Water Vehicles" is now refused whatever its description says, since those are proficiencies, not things a character owns.
- When an older saved game is first converted to the engine's record of who is where, a character is recorded as having joined the party only when their name exactly matches a party member's (#855). Before, one shared word was enough: with a hero named Wren Ashby, "Ashby the Miller" was recorded as having joined, and "Thane's Hound" joined with Ranger Thane. Old companion memory files now load only into the companion with that exact name, so memories saved under "Marcus" no longer load into a different companion called "Marcus Vane".
- During character creation, answering the Dungeon Master with "cancel", "quit" or "exit" no longer ends setup: "Cancel that, keep the longbow" now reaches the Dungeon Master like any other answer (#855). Saying that you want to stop for now pauses setup with your choices kept, as the words did before; Ctrl+C and the headless quit command still pause at once. Nine functions of the old step-by-step character wizard that nothing called were removed.
- A companion asked to remember something now finds the memory the player means: the recall step reads the player's line together with that companion's own memories and names the ones it refers to, instead of counting shared words against a fixed word list, which could miss a memory described in other words or drop the one the player named for two others. Only that companion's own memories can be recalled, at most two, and a memory the party never had is still recalled as nothing (#855).
- Loading a game always adds the "player has returned" note when the last message is not one. The game used to look for the words "Resume the game, the player has returned" anywhere in the last message, so a player turn holding them (a game closed right after the player typed them) suppressed the note; the note now carries its own marker and is found by it. Also removed unused module-transition code, with the T066 summary call it alone used (#855).
- When the game folds older turns at one place into a short summary, it no longer sends system context as conversation to summarize because the context mentions the word "summary": at a game's first place that sent the whole DM rulebook prompt, the companion context and the world atlas along with the turns. Only the player's and the DM's turns are summarized, and only the game's own location-change marker starts a place's turns (#855).
- The chronicle that replaces older turns after a long journey is no longer rejected by word checks: a faithful chronicle that named a place by its short form or wrote a number as a digit was sent back up to three times, and after three rejections the turns stayed uncompressed and the attempt ran again at every later move, while invented romance in words not on the list passed. The chronicle prompt's own rules on keeping to the record are unchanged. Keyword event extraction whose results never reached the chronicle prompt was removed with it (#855).
- The companion and character sheets the DM sees each turn now show each attack's kind from the sheet's own melee/ranged/spell field, so a longbow is no longer shown as a melee weapon because its description never says "ranged"; resistances are shown as the sheet lists them instead of being merged into a plain poison resistance, and a feature's bracketed detail is always kept (#855).
- In a game whose temporary effects could not yet be upgraded (#1128), a rest now comes only from the game's rest action: a short or long rest clears the party's rest-bound effects, where it used to clear nothing, and a character update that merely mentions a rest ("Wren cannot take a long rest here") no longer clears anything (#855). The one-time upgrade now pairs an old effect with a sheet effect only by its whole name ("Bless spell" is no longer paired with "Bless"); an unpaired one becomes its own effect, and the upgrade still refuses any change to the visible sheet.
- At startup, the adventure and character menus now take only the listed number or the whole listed name (any case or spacing); part of a name no longer picks anything (#855, #193). Typing "no" at the character menu loaded a character named Norn, and "watch" picked The Thornwood Watch. The game now prints the numbered list under the Dungeon Master's welcome, a new character is "new" or the number after the last character, and the provider retry prompt takes only the offered "retry" or "cancel".
- Out of combat, each companion now judges the player's last action for itself: the game no longer decides whose relationship can change by finding a companion's name, or one word of it, in what the player typed (#855). "I scout ahead" counted as naming Scout Kira, so only Kira could react, and thanking two companions by name let neither react. Each companion's relationship check already answers "no event" when the action does not concern it; on a turn where the player names one companion, a party with several companions now makes one such check per companion instead of one. Companion thoughts are listed in party order.
- The travel graph no longer reads an area name out of a connection's description: a legacy area file whose connection entry is an object took the words after "toward the" or "to the" ("east of the river") as the area name and wrote them back into the area file. The entry is now repaired only from its typed name or area id, and a description-only entry is left as written; every route still comes from the typed location ids (#855).
- The module-end campaign record of relationships now reads the player's own words as well as the chronicle, so a promise the player made is kept and leaving is no longer recorded as a refusal; each NPC it names is marked as dealt with, only seen, or only heard of, only those the party dealt with are kept, and the party's own player characters are never recorded as a relationship (#625).
- A new character can no longer take a name with a status word (corrupted, wounded, elite, enhanced): the party add, combat, the NPC builder, the startup wizard and module generation ask for its proper name instead, and the NPC builder keeps the name it is given. A game saved earlier gets its NPCs' proper names once at load, after an automatic save, so a companion such as Ranger Gareth is found by his roster name again (#1119).
- In a fight, when the DM asks for a roll and its request already says "type roll and the game rolls", the game no longer adds that sentence a second time (#1103).
- The Thornwood Watch names its people properly: Wounded Ranger Gareth is Ranger Gareth, Wounded Scout Neris is Scout Neris and Corrupted Ranger Thane is Ranger Thane, in the module files and their portraits, so a recruited companion's roster name and character sheet agree (#1119).
- Leaving items in a new chest or cache now puts them in it; the game no longer reports the container as made while the items stay with the character (#377)
- An NPC from the compendium is matched by the same name key as its character file, so a different spelling of its name no longer gives it a second sheet in combat (#445).
- A Load during a fight that the welcome-back narration started now logs "Startup welcome superseded (restore)" as info every time, instead of "(None)" as a warning when the fight ended before the Load reached the welcome: the combat fence keeps the reason it stopped the fight (#1038).
- A fight no longer re-sends a refused AI provider call forever: when a combat call is refused (out of funds or quota, API key rejected, no model access, or another completed error), the fight stops with one line that says why, is saved as it stands and stays active, and continues when you load your game (#1087).
- The scene check now sees what is stored in the party's chests at the current place, so taking out an item stored earlier is no longer refused as invented (#388)
- A character saved before #894 as characters/.json (a name with no Latin letters) is found again: a lookup by its name finds its sheet, a fight that refers to that sheet loads it instead of looking for characters/json.json, and a companion saved there is in the list whose memories are kept (#1082).
- When combat narration falls back to the game's own sentence, it no longer reads out damage and HP numbers; it says who hits or misses and who goes down (Refs #511).
- When module work held the module lock for more than 5 seconds as a fight ended, the fight's record was not written to the location (an older fight lost it; a current one repeated its summary call and stayed unfinished until a later turn). The record now waits for the module work, as the travel record already does; Load, Reset and Quit still end the wait (#453).
- Item ids on a hero's sheet saved before #894 as characters/.json (a name with no Latin letters) are now protected like every other sheet's, so a new item id never repeats one of them (#1074).
- A chest item that had no id (an old save or a hand-edited chest) no longer gets an id that another character or chest already holds, so it can still be taken out (#1073)
- When the AI provider refuses a request on the player's account (out of funds or quota, API key rejected, no model access), more places now say why instead of a generic line or nothing: a refused follow-up after an action (such as the narration after a fight) ends that turn with the account reason and the game keeps running, where before it stopped the game; an action, a level-up (which now ends at once instead of asking to retry), the startup welcome's follow-up and the terminal startup welcome say why; and resumed combat in the terminal shows the failure line instead of a recovery notice (#442).
- A journey resumed after a restart no longer writes replaced characters into the area it leaves when that area file holds a damaged byte; the area is left as it is for repair, the departure is still recorded in the journal, and a warning names the file (#1072).
- Companion voices are told what the current moment really is: in a fight it is the game's account of the encounter and your declared action, not words you spoke to them, and out of combat a request you make for yourself ("help me") is about you even when it names a companion (Closes #430).
- After a resumed fight, a party tracker that names its area and location but has no location id now pauses the game with the "no readable location" message, as a missing name already did; the player and party panels find the people at the current location the same way as the rest of the game, so a briefly locked area file is retried and a damaged one is named in the log (#850)
- A world with more than 702 areas no longer gets location ids the game rejects ("[A01", or a random "MKEE18" that two areas could share): prefixes go on to AAA-ZZZ, one shared scheme serves the builder, the story-first generator (its 27th area got "[") and the module stitcher, and existing ids keep their letters (#646).
- Two characters buying the same item, or an item added after a stored one, no longer end up sharing an id that hides one of them (#1060).
- A Cleric who chose the Thaumaturge Divine Order now adds their Wisdom modifier (at least +1) to Intelligence (Arcana) and Intelligence (Religion) checks, as SRD 5.2.1 says. The DM's check line shows the higher total, and a listed Arcana or Religion value on the sheet includes it from the next game start (#1077).
- Companions no longer hear the game's own notes ([COMBAT CONCLUDED], storage and system lines) as things your character said, and those notes no longer reach a companion's remembered moments; the adventure chronicler sees only your own words as yours (Closes #449).
- Outside a fight, a spell a feat lets you cast once without a spell slot (Magic Initiate's level 1 spell) now uses that free cast first; before, the DM always spent a spell slot, so Brannoc's first Bless after a long rest cost a slot. The feat's use comes back on a long rest (#891).
- A generated monster that lists its skills or senses as an empty list (`[]`, a creature with none) is now saved with an empty set (`{}`) instead of failing the schema twice, so the fight starts on the first try with one pre-combat save (#886).
- Spiritual Weapon's attacks are now asked for and scored by the game like Fire Bolt's: you roll the d20, then 1d8 on a hit (2d8 on a critical, +1d8 per slot level above 2), and the game adds your spellcasting modifier once; the weapon's later bonus-action attacks are scored the same way (Closes #724).
- An NPC renamed during a fight keeps its attack prerolls and its combat tooltip, which now read the sheet recorded for the encounter; a sheet saved in a non-UTF-8 encoding is found by its name (#938).
- A Cleric with the Protector Divine Order, or a Druid with the Warden Primal Order, saved before character creation applied the order's grants now gets them at the next game start: Heavy armor training (Medium for Warden) and Martial weapons are added to the saved sheet, and one line says so. A sheet that already has them, in any wording the rules read, is left as it is (Closes #888).
- In a fight, a Second Wind that spends its use but declares no healing is sent back to be ruled again, so the use is never spent for nothing (#939).
- A feat's own uses (Magic Initiate's free cast) now show on the DM's character sheet line, a feat use spent outside a fight is kept instead of coming back, and a sheet update can no longer refill a feat's use without a rest (#937).
- During a level-up, a guide answer the rules refused (for example an invalid hit point method) no longer reaches the DM's history; each level-up answer now records the player's answer and the one reply the player was shown, as the start and the end of a level-up already did (#1056).
- A new NPC is given the game's SRD 5.2.1 species and backgrounds, with ability score increases from its background, instead of an older edition's race table in the builder prompt (#1055).
- When the game asks you to roll a spell's dice for a given spell slot level (an upcast Cure Wounds at level 2), the DM can no longer then spend a slot of a different level: it is told to spend the level your dice were rolled for, and your roll stays (Closes #942).
- A headless game folder (`--game-dir`) made by an earlier version now gets this version's prompts, schemas and rules data when it starts; before, it kept the copies it was made with, so later prompt and rules fixes never reached it (#899). Files only the folder has, the game's own files (companion memories, the bestiary, characters, saves, modules), and a folder already up to date are left as they are; a start that updated anything says so in one line.
- A spell can no longer be cast with a spell slot below its level (a 2nd-level spell on a 1st-level slot), and the game no longer suggests one when it corrects a cast; spells it does not know are unaffected (Refs #942).
- When a level-up ends, the DM now sees how it ended (the new level and hit points, or that nothing was applied and why), not just the player; before, only the start of a level-up and the guide's questions reached the DM's history (#1044).
- A new character or companion whose name has no letter or digit (for example "???"), or whose name matches one of the rules engine's own reserved names (Attacker, Target, Save Source, Roster Conversion), is refused with the reason, so another name is chosen; existing characters are not changed (#949).
- A saved character with more weapons equipped than two hands can hold (Scout Elen: Longbow, Shortsword and Short Sword) is no longer refused by the rules engine, so their armor class, attack rows, damage and level-up work again; the extra one is treated as carried and the saved sheet is left as it is (Closes #960).
- Two characters whose names have no Latin letter or digit (for example Korean or Cyrillic names) are no longer merged into one in the rules engine; each now gets its own engine id, and every other name keeps its id (#948).
- Raising Constitution at level-up now raises hit points as the rules say: the new level uses the new modifier, and every earlier level gains the difference. Before, the new level used the old modifier and earlier levels gained nothing (#1045).
- When the DM stores or takes an item, or levels a character up, without naming the character, the reply is sent back to name one from the party; before, the item moved in or out of the first party member's pack and the level-up stopped with "no sheet for None". In a fight, an HP or condition update that names no one is sent back to the combat model instead of being lost at the end of the fight (#959, #1048).
- Handing a companion part of a stack a second time no longer fails, and an item handed over or taken from a chest can no longer share its id with one kept elsewhere (#1039).
- On Windows, travel departure, cache, capture and generation file locks now wait for another game process instead of failing after about ten seconds (#944).
- A fight's round summary no longer says a Great Weapon Fighting swing's damage dice "count as" the same numbers when no die rolled a 1 or 2; it still says so when one did (#941).
- When a move's prepare step fails and its record cannot be read or removed, the player still gets the plain "the move could not be prepared" line; the record is left for recovery (#943).
- A feat that raises an ability score at level-up (Grappler, an Epic Boon, or Ability Score Improvement named as a feat) now applies its increase; before, the feat was saved and the increase was lost. When the answer leaves the ability out, the level-up asks for it (#424).
- An internal error while the DM's response is being checked now ends that check at once with its own message, instead of being retried five times and reported as an AI provider failure (#950).
- A new NPC is given its class's SRD 5.2.1 spell list from the game's spell repository, up to the spell level it can cast, instead of an older edition's lists in the builder prompt (#1001).
- The Thornwood Watch: travel between Hermit's Refuge and Wolf's Den Cave, Wolf's Den Cave and the Ambush Site, and Scout's Watch and the Supply Depot now takes the direct path both ways; the module's maps and location index match its areas (#1033). Takes effect on a new game or Reset.
- An unexpected error while a level-up is being set up or answered now ends that level-up with a line saying nothing was applied, and the game goes on; before, it stopped the game loop and left the busy indicator on (#539). The crash #539 reported, on skills stored as a list, was fixed by #777.
- A level-up that names someone outside the party is now refused before the reply is accepted, and the DM is shown the exact party names to use, as for a character update (#423). Advancing more than one level at a time, or without the experience points the SRD table requires, was already refused when the level-up starts.
- Levelling up now adds the extra hit point a Dwarf's Dwarven Toughness gives every level, and a Draconic Sorcery sorcerer's Draconic Resilience (+3 at Sorcerer level 3, then +1 each level). Before, only a new level 1 Dwarf got the bonus. Heroes who already levelled keep their current hit points (#858).
- A character with a very long name no longer makes the rules engine refuse the whole party world; the name part of its engine ids is shortened so every derived id fits, and every shorter name keeps its ids (#1022).
- A worn item with a very long stored id, or with eleven or more armor class bonuses, no longer makes the rules engine refuse the whole party world (#1023).
- Taking items out of a chest now gathers matching stacks (two coils of rope come out as one stack of 2) and adds them to the same item you already carry, as handing them over does (#1026).
- In a fight, the roll request names your weapon ("Longsword") instead of the game's internal attack label ("Longsword (Strength)") (#860).
- Putting a second handful of the same item into a chest no longer fails, and a chest entry the game cannot read is kept instead of disappearing at the next visit (#1026).
- A welcome-back cancelled by Quit, Reset, Load, Exit or by typing first is logged as information, not as a warning; the warning stays for a cancel with no recorded cause (#990 follow-up).
- Quitting or resetting during a fight that the welcome-back started no longer shows a stray "Combat paused safely" line, and a normal Load, Reset or Exit no longer logs a warning (#990 follow-up).
- If a file cannot be copied while saving, the game now says the save failed instead of reporting success, so loading that save can no longer silently drop your chests, journey record, effects or a character; a save that did not finish is no longer offered in the Load list (#1003).
- In a long fight, an earlier round whose log names no initiative is now compressed like the others instead of being kept in full after its summary is refused (#1008).
- In a fight, an answer that names your weapon (for example "I attack the spiders with my mace", or "I rolled 15" with the mace) is no longer refused with "That die does not match this action" because of the weapon notes the game adds to your words (#1008).
- If saving the welcome-back hits a brief lock wait, a line you type in that moment again replaces the welcome instead of waiting behind it (#990 follow-up).
- A DM reply that repeats a key (two "actions" lists) is sent back for a corrected draft instead of silently keeping only the last list, which dropped the fight a welcome-back had started (#1018).
- A very long ammunition name or storage container id no longer makes the rules engine refuse the whole party world; over-long engine ids are shortened, and every id that already worked is unchanged (#1004).
- Arrows taken out of a chest now join the sheet's quiver even when it is named the older way (Arrow), and a chest holding arrows from several deposits gives back up to the full amount stored (#971).
- The concentration save after damage now shows the Bless die the game rolled, for example "rolled 13 +2 +2 (Bless 1d4, the game rolled) = 17"; before, the die was counted but not shown, so the numbers did not add up (#1014).
- When your own action calls for a check (reading someone, searching, climbing), the game now always asks you for the roll and shows the result, instead of the DM rolling it in secret while telling you to roll (#1009).
- A companion recruited with `"level": null` (or an empty level) is built at the party's level, as when the level is left out, not at level 1-3 (#1007).
- A campaign whose characters folder holds a second sheet with a character's name (for example a leftover test copy) now converts its temporary effects, using the file the game itself opens for that name and leaving the copy untouched, instead of refusing at every start (#1005).
- Generated modules keep quest ids out of place and feature names (#989). The location writer is told that names are what the player sees, so ids such as SQ004 stay in the DM's notes.
- A fight started by the welcome-back scene no longer ends silently when you type your first action (#990). Your input waits for the fight instead of cancelling the scene, and a combat turn stopped for an unknown reason now pauses and keeps your turn.
- In the web player, a requested check now shows the extra die the game adds, for example "+ 1d4 Guidance (the game rolls)" when Guidance or Bless is on you (#984).
- In a fight, when the DM corrects one combatant's action, the actions already approved earlier in the same round now stay as approved, so the round no longer loops on two companions taking turns being refused (#435).
- The storage helper now sees a character's ammunition, so asking to store arrows no longer fails with 'Character does not have Arrows' (#366).
- In a fight, when you use a potion or other item you have none of left, or shoot with no arrows or bolts left, the DM now tells you and asks what you do instead, instead of picking another action for you (#968). This extends the same rule for spell slots and class features (#671) to items and ammunition; nothing is spent.
- After you roll a check the DM asked for, the result (your roll, bonus, total and the difficulty, success or failure) now shows right away under your dice, before the DM narrates what happens (#530).
- A character update that names no character is now sent back to the DM to name one, instead of being written to the first party member's sheet (#914).
- A hero saved before Fighting Styles were recorded as "Fighting Style: <name>" (for example "Fighting Style (Defense)" or "Fighting Style (Archery)") now gets the style's effect at their next level-up, which records it the new way and says so; until then the game log notes it (#760).
- A companion speaking in character now knows how much ammunition it carries: its in-character voice sees each ammunition stock with its count (for example "Arrow x19") after its equipment, so it no longer says its arrow count is not recorded (#359).
- A Fighter with the Defense Fighting Style now sees its +1 Armor Class listed as "Fighting Style: Defense" in the armor class breakdown, not as a bonus from their armor (#759).
- A character sheet that lists proficiencies the way the rules print them ("Martial weapons", "Light armor", "all armor") now has those proficiencies counted by the rules engine, the same as "Martial" or "Light" (#896).
- A recruited NPC is now built from the adventure's own description of that person, so the companion matches the character the players met even when the recruit action leaves race or class blank or names others; the recruit build also runs inside the game instead of a separate command, so a cancelled turn stops it cleanly (#534).
- The Thornwood Watch no longer shows a quest id in a place or feature name: the cave is now just "Wolf's Den Cave" and the watchtower bells are "East Tower Bell" and "West Tower Bell" (#989).
- When you attack in a fight, the DM now describes your swing or spell in its own words before asking for the dice; the exact dice to roll and the option to type roll stay the same (#860).
- An item with a very long name no longer stops the rules engine from loading the whole party (#566). Its engine id is now kept within the engine's size limit by shortening the name part, so every engine step for that party works again; ids already on a sheet stay as they are.
- A turn no longer fails with "the AI provider call could not be completed" when the response checker's debug file cannot be written (a file held by another program, a read-only or full disk); the debug copy is skipped and the turn goes on (#342).
- Choosing an existing character whose file has gone missing, is empty or is broken no longer ends setup; the game says the file is unavailable and asks again, and a file another program holds is waited for (#338).
- Spending or adding ammunition by a plural or older name (Arrows for a sheet row named Arrow) now changes that row instead of being refused or starting a second row (#358).
- Bless now adds a d4 to attack rolls, saving throws and the saves the rules engine rolls, instead of a flat +1, and Guidance adds its 1d4 to every check with the skill the caster chose (#889). An effect modifier could only hold a whole number, so Bless was stored as +1 every time and Guidance was not tracked; a modifier can now hold a die ("die": "1d4"), and the rules engine holds it too (engine 9771de5). In a fight the game takes the die from the fight's dice, so a replayed fight rolls the same, and shows it beside the d20; outside a fight the engine rolls it. This covers blessed attacks, a party member's saves in a fight, spell saves, concentration saves, and checks and saves outside a fight. The roll prompt names the die the game adds; the player still types only the d20. Two casts of the same spell add one die. Guidance is tracked as a concentration effect (up to 1 minute). A die on a plain ability check (such as "abilityCheck.wisdom") is not rolled yet: the effect applies without it and the game logs a warning.
- Loading a save made before any storage container existed now removes the current game's `player_storage.json`, so chests and their contents from a later point in the game no longer survive into the loaded game. Saves that include storage load it as before (#468).
- An empty or broken JSON file in a characters folder (for example an old 0-byte `ranger_thane_temp.json` that saves carry) no longer stops the game at startup: the effects conversion skips it and records it in its report. If the broken file is a party member's own sheet, the conversion waits instead, so that member's older effect bonuses are not dropped (#408).
- On Windows, a hero or companion whose name uses Korean, Chinese, Japanese, Cyrillic, Greek or other non-Western letters can now start a fight, and a new monster whose description holds such letters or math symbols no longer fails to build (#895).
- A hero or companion whose name has no Latin letters (Korean, Chinese, Japanese, Cyrillic, Greek...) now gets their own character file; two such characters no longer share one sheet or block each other (#894).
- When rebuilding companion memories at startup stops on a journal entry it cannot finish, the other entries still being read in parallel are now cancelled, so startup no longer waits on work it is going to discard (#429).
- Second Wind now restores 1d10 plus the fighter's level. Before, the fight sometimes healed only the die roll, so a level 1 fighter got 1 hit point too few (#881).
- In a fight, when you ask for a spell or class feature you have no slot or use left for, the DM now tells you and asks what you do instead, instead of picking another action for you (#671).
- With the Local/Custom provider, changing the custom model in Settings now rebuilds compressed chronicle sections with the new model instead of reusing ones the previous model wrote (#402).
- A module added to your world in the background no longer reads like a story event (#795). The notice uses the module's own title (apostrophes included), says it is a new adventure you can travel to, and appears as a system card once the opening scene has settled instead of as Dungeon Master narration.
- Character creation is easier to read (#792). The Dungeon Master now puts each open decision on its own "- " line with its options, asks three or four decisions per turn (background, then species, then class), and shows the final build as labelled sections ending with "Approve this build, or tell me what to change.". The web client lays out such lists, labels and bold text line by line; ordinary narration displays exactly as before.
- A night's sleep no longer counts as two long rests (#892). The game leaves 16 hours between long rests, a sleep "until morning" keeps the morning the DM narrates instead of being stretched to a full 8 hours, and a rest only lands when the story shows the party resting.
- On Windows, a chronicle compression that finds the compression cache held by another game process now waits for it, instead of giving up after ten seconds and sending the full history for that turn (#403).
- Arrows, bolts and other ammunition can now be put in a chest or other storage and taken back out: stored ammunition leaves the character's ammunition count and comes back to it (#366).
- Recruiting a companion whose character sheet could not be built no longer reads as a successful join: the DM is told the companion has not joined and the rest of that response does not run (#534).
- A newly generated NPC is built from the game's SRD 5.2.1 class tables: the builder is given each class's current features and numbers instead of the older edition's lists, and the new sheet starts with its class's spell slots and feature uses (a level-1 Ranger is now described with Favored Enemy and Weapon Mastery instead of the older edition's Natural Explorer, and starts with two level-1 slots and its Favored Enemy uses) (#533).
- The DM now sees how much ammunition a companion carries: the shortened companion sheet lists ammunition the way the full sheet does, so the DM no longer says a companion's arrow count is not recorded (#359).
- A character sheet change that tries to remove ammunition under a name the sheet does not list (Arrows when the sheet says Arrow) is now refused with the sheet's own names, so the DM can say it again, instead of being reported as done while nothing changed (#358).
- GPT-6 models that stream a short "commentary" message before their answer no longer break the reply: only the message labelled as the final answer is read, so the game no longer gets two JSON objects back to back ("Extra data"). Output without labels is read whole, as before (#961).
- A new character whose armor or shield was written without its armor numbers (for example Chain Mail with no base armor class) now gets them from that item's SRD entry when its name is exact, so the rules engine works out its armor class, initiative and passive Perception before it is saved (#573). Before, such a hero was saved with the armor class as written, initiative and passive Perception as the author wrote them, and armor the engine could not read. Saved characters are unchanged.
- Saves now keep a check that waits for the player's roll, and Load and Reset no longer carry over the current game's pending checks or unreported check results (`modules/checks_state.json`, #940).
- In a fight, when the DM tries to end an effect your character does not have (such as tearing free of webbing that never caught you), your action now resolves after one more try instead of the DM re-ruling it over and over (#725).
- Ammunition bought from a merchant now joins the stock a character already carries under an older name (20 Bolts bought with 60 "Crossbow bolt" make one stock of 80) instead of starting a second stock of the same ammunition, and new ammunition rows are named as the catalog names them. Saved sheets are not changed (#552).
- The shortened character sheet the DM reads for companions no longer folds Perception, Persuasion and Performance into one "per" skill: skills and expertise are listed by their full names (#553).
- During character creation, a follow-up question the reviewer accepts is now shown to the player even when the reviewer also marks it as needing the player's answer, instead of being refused as an invalid review and costing the turn until the build was handed back (#887). An accepted final character that still needs the player is refused as before. The reviewer is also told that this mark is for a rejection the author cannot correct without the player.
- Fifteen Keep of Doom loot items (potions, antitoxin, scrolls and two vials) now name a standard item or state what they do, so they can be used in play (#913).
- Three Thornwood Watch loot items now say what they do: the explorers' two healing potions and the Hart's tears state how many hit points they restore, and the vial of alchemical fire is the standard Alchemist's Fire, so they can be used (#913).
- An NPC named in an encounter, a combat turn, an encounter update or a party change is now matched to its own sheet only: the sheet recorded when the encounter was built, else the exact name. A name that only shares a word ("Scout", "Kira", "Captain Bryn") no longer loads, syncs or writes another NPC's sheet or an old backup file; an unreadable sheet is skipped instead of failing the lookup (#855).
- When the player's message that starts a fight declares their own first action (for example "I hurl my javelin at the nearest wolf"), that action is now kept and offered back at the player's first turn in the fight, instead of being lost when combat begins (#882). The game shows "Your declared action: ..." and puts the text in the input box (web and React clients) or sends it on Enter (terminal); the player can send it as is or type another action. It is offered once, and a resumed fight does not offer it again.
- A new Cleric who chooses the Protector Divine Order, or a Druid who chooses the Warden Primal Order, now gets the armor training (Heavy or Medium) and Martial weapons proficiency the order grants (#888). An order the character creator records under another name is sent back to it with the exact name to use.
- The React player builds again after PR #915 (#919): the app's TypeScript config no longer compiles the test files, which import Node modules.
- Magic Initiate's free level 1 spell is now a tracked use (#891). The feat's "cast it once without a spell slot" had no field, so the free cast was never spent or was paid with a slot; a feat can now carry its own use pool (feats[].usage), which the game spends, refuses at 0 and refills on a Long Rest. New characters and level-ups get it full; a character who already has the feat gets it on the next Long Rest.
- Typing "roll" now answers a roll the DM asked for in combat, not only the game's own attack prompts (#877). The game rolls the requested dice (all of them, such as 1d8+1d6) and the DM receives the result, and every such request says that "roll" is accepted. Before, "roll" was sent to the DM as text and the DM asked again.
- A player's bonus-action roll that comes before an attack is no longer dropped (#880). "I use Second Wind, then attack" opened the game's own attack roll and threw away the DM's request for the 1d10 heal, so Second Wind was never used; now the game takes over the swing only when the DM's request is for that swing (its attack or damage roll), and any other roll or choice is asked for first.
- Typed spell rules no longer switch off on a Windows checkout (#890). A clone made with Git's line-ending conversion stores data/spell_repository.json with CRLF endings, its byte hash then differed from the one the typed spell tables record, and every spell save, spell attack and roll check fell back to the model's own numbers. The recorded hash is now compared with line endings read as LF and a mismatch is logged once instead of turning the typed tables off, and .gitattributes keeps that file LF in new checkouts.
- A travel turn whose side changes could not be prepared no longer stops the game: a sheet change the rules refuse, a storage change or a new companion whose sheet cannot be made is dropped and the move goes on, with one notice on arrival; any other failure ends that turn cleanly and the game goes on (#855).
- A spell cast with a slot is scored at the level of the slot it spends (#855). A reply that spent a 1st-level slot but claimed slotLevel 3 had Guiding Bolt deal 3rd-level damage, and another creature's slot record could set the level; now the caster's own spent slot decides, a slotLevel that disagrees with it goes back to the DM to correct, and only slot names of the sheet's form (level1 to level9) are read.
- Giving ammunition to a companion now moves the ammunition count the game uses, so both characters' Character panels and shots show what each one holds (#902).
- A roll prompt for a requested check no longer gives away what the roll is meant to find (#883): the DM is told to name only the attempt in the check's reason, the turn validator rejects a reason that names the hidden thing, and an NPC being read or pressed holds back the answer until the roll is in.
- Great Weapon Fighting now works: on a melee weapon held in two hands (a Two-Handed weapon, or a Versatile one used two-handed), a 1 or 2 on a damage die counts as a 3, for dice typed or rolled with the dice tray, for "roll", on a critical hit and for companions (#879). For such a swing of two or more dice the game asks for each die, and the fight record keeps each die and what it counted as.
- A new character whose name has accents can now be created: the startup DM is no longer told to write ASCII, it sees its own earlier answers with their real letters, and a sheet that comes back with a broken letter (a control character) is sent back to the DM to correct before review instead of costing a full review each time (#874). When a build is handed back, the notice now says "I could not finish that build yet." instead of naming a rules question that may not exist.
- Equipping a stack (Javelin x8) is no longer sent to the rules engine as a one-unit equip (#876). The engine wears exactly one unit, so the swap "Greatsword off, Javelins on" was refused as "cannot use or lose 0 (not enough stock)" and nothing changed. The stack now stays carried and unworn while the rest of the change is kept, the DM is told in one line that it is carried, and unequipping or using up an older sheet's "equipped" stack is no longer refused. A refusal of an equip now names the engine's rule instead of a shortage.
- A monster or NPC whose generated stat block fails the schema is now retried with the validation error and its own previous answer, instead of the same request again, and the monster prompt states that skills and senses are objects; a fight no longer fails to start because a creature listed its skills as [] twice (#886).
- A character named in an action is now matched exactly: updateCharacterInfo, item and coin transfers, removeEffect, awardExperience, rollCheck, expendCharges, acquireItem and combat updates no longer go to a different character whose name only shares a word or part of a word ("Scout Elen" was written to Scout Kira, "Brother Tomas" to Brotherhood Guide Ana). A name that is not exact is refused before anything is written, and the DM is shown the exact names to use (#855).
- A change dropped on the road is no longer described by the journey narration (#855).
- A monster lying in wait to ambush the party is no longer marked surprised when the party spots it first (#882). Spotting the ambush cancels it, but the monster had already noticed the party, so by the rules it is not surprised and keeps its first turn. The DM's and the reviewer's instructions now say so.
- When the player readies gear, drinks a potion or pays before setting off and asks to move in the same message, the DM now does the step first and invites the move as the next action on its first try (#875). Before, the DM's instructions did not say this, so its first replies tried to do both and were rejected, which cost several extra model calls before the same result.
- A purchase the DM names wrongly (an item name the catalog does not have, such as "Trail Rations" for Rations, or a quantity that is not a whole lot) is now corrected before the DM's reply is shown, instead of being shown and then refused (#878). And when a change is still refused after its narration was shown (for example a purchase the character cannot pay for), the DM is told the player has already read that narration and continues it instead of retelling the scene.
- The Thornwood Watch hermit's healing potion is now a standard Potion of Healing that states what it restores, so it can be drunk (#903).
- A fight no longer fails to start when the DM picks a monster count inside a location's listed range, and a challenge the player makes of an NPC (a duel, a surrender, a parley term) is answered before any fight starts (#885). Before, the reviewer rejected a count such as two bandits from a "2-4" group as invented, and treated a duel offered with a drawn weapon as the start of combat, so the turn was rejected until it was dropped. The DM's and the reviewer's instructions now say both, in their full and compressed forms.
- Monsters and NPCs created for a fight are now built for the party's real level: the party level is read from each character's sheet file instead of a path made from the display name, which fell back to level 1 for any multi-word name (#873).
- A travel turn that adds an NPC who has no character sheet yet now creates the sheet and moves the party; before, it raised a TypeError that ended the game session, and the next start discarded the planned move (#893).
- A turn whose chronicle sections were all already compressed no longer leaves the compression progress banner on screen; such a pass is silent again (#901).
- A fight with a named NPC whose name carries a status word (for example "Wounded Ranger Gareth") now starts: the combat builder gives the NPC builder the NPC's name and loads the sheet it saved, and an NPC sheet already saved under the cleaned name is reused (#884).
- A travel turn that also asked for a character sheet or storage change no longer waits forever when the model never gives a usable answer: after 3 tries the change is dropped, the travel goes on, and the player is told once that it was not made and can say so again in the next message. Before, the model was asked again without end and the turn never returned (#855).
- A character update no longer guesses from the wording of its change which sheet fields it must return (#855). Before, eight word patterns forced fields the change did not touch (for example "Traded the old map for news" forced coins and gear), and an update that could not supply them was dropped after three tries; other wordings let half a change through ("Kira drinks a potion of healing, HP 6 -> 13" healed without using up the potion). The DM now lists the fields a change touches in a new "affects" list on updateCharacterInfo, and the update must return every one; a malformed list goes back to the DM as a correction before anything runs. On Gemini, a listed hit point, coin or spell slot change is asked for as the signed change the game accepts, never as a total. Rest-bound effects now end only through the rest action: an update that merely mentions a long or short rest ("cannot take a long rest here") no longer ends them. Updates without the list, older saves and fights from before the current combat system require no particular field.
- In a fight, the DM's request for a player roll now states what the roll is for (attack, damage, healing, save, check, or the spell's own phase) beside its die, and the game checks the two against each other instead of reading the request's wording (Refs #855; #853). Before, a damage request that mentioned the attack roll before it was stored as a d20 request, so the player's correct damage die was refused, and a spell's damage request that mentioned the spell attack was checked as a d20 and sent back as wrong. A request without its phase, or with a die that does not fit it (an attack not on a d20, damage or healing on a d20), goes back to the DM to correct. A roll already asked for in a saved game is answered as it was asked.
- Four fixes to new-character creation (#855). A sheet that writes Defense as "Defense Fighting Style" is no longer refused over and over for an armor class the engine never grants. A Fighter whose sheet does not record its Fighting Style in the exact form level-up writes is sent back with the exact form and the valid styles, instead of committing without the style. A Dwarf's level-1 Dwarven Toughness now comes from the species, so "Dwarven Toughness (Hill)" or a missing trait entry no longer leaves the hero one hit point low, and a doubled entry no longer adds 2. Names written in Chinese, Japanese or Korean are no longer stripped from the sheet; only emoji are.
- After a fight, when the automatic follow-up tried to change a character sheet, the player's notice no longer says the fight settled gear and rewards: it names what combat applies (damage, ammunition, combat XP) and invites loot or other changes in the next message. In a fight, the engine now records the weapon each character last used for each kind of attack (melee, shot, thrown), and the DM is told to pick that weapon for a bare "shoot", "throw" or "swing" instead of guessing, which could spend the wrong ammunition (#851).
- A player turn that contains words the game uses for its own history markers, such as "Module transition:", "Location transition:" or "=== LOCATION SUMMARY ===", is no longer taken for one of those markers. Before, such a turn could be dropped from the saved conversation, left out of a compressed summary, or cut the history in the wrong place when the party travelled. Markers the game writes now carry a field naming their kind, and markers in existing saves are still recognized by their exact wording, so saved games read as before.
- In a fight, whether the game rolls the player's weapon attack itself or leaves it to the DM now depends only on the die the turn already asked for and got an answer to (a d20), as the game recorded it. Before, a d20 named anywhere in the DM's question text (for example beside a damage roll, or in a choice) also counted, and the game's own scored swing was skipped for that turn (#852, follow-up to #830).
- On a short rest the game now rolls the hit dice a character spends and shows the roll; the DM names how many in the rest action instead of asking the player to roll (#840, #847).
- After a won fight, an area file that cannot be read cleanly (for example one invalid byte) is no longer written back with the bad bytes silently replaced; the fight's record is kept and one line names the file and the cause (#850). Travel now finds the location being left by its id, through the same reader as the DM note and combat start (#448), instead of by its name. A healthy area file is written exactly as before.
- When looking up a module's starting location fails with an unexpected error, the log now has one line naming the error and the start used, with its traceback, instead of a "Could not get starting location" line that read as a crash. That start, taken from the module's area files, is now checked against the module like the other fallbacks (#821), so the entry is no longer refused when that location is invalid: the party enters at the module's first valid location instead.
- Two fixes to the automatic save before a fight (#845, follow-up to #836). A Load or Exit pressed while that save is being written now takes effect at once, and a read-only save stop it meets now ends the session as other saves do (#654); before, both were logged as "checkpoint not saved" and the fight was built anyway. Old automatic saves are now pruned only by a marker the game writes into their save data, never by their name, so a save the player or DM names "Auto-save before combat..." is never deleted. Automatic saves made before this change carry no marker and are kept.
- The party's current location is now read in one way for the DM note, the location context, the DM-response check, the conversation history and combat start: by the location's id, as strict UTF-8, with a briefly locked file retried (#448). An area file that is missing, unreadable or without that location now leaves one warning naming the file and the cause, and each place shows what it showed before; before, one invalid byte made combat start and the DM-response check stop with an error while the DM note silently replaced it. The DM note and the location context now find the location by its id rather than its name, as the other readers already did. Other readers of the area file are unchanged.
- On a plain look-around turn the DM no longer hints at loot that the location's record calls hidden or concealed (#629). Both DM prompts (the full one and the compressed one the game uses) now say such an entry stays unnoticed until the party searches that spot or succeeds on a check that matches it. Nothing else in the prompts or the code changes.
- When a module is entered without a named destination and the model's start cannot be used, the game's own fallback start (the first location of the first area) is now checked against the module before the party is sent there (#821). A fallback the module would refuse no longer blocks the entry: the party enters at the module's first valid location instead, or at the same location with its area corrected. It is still used only for that entry and not saved.
- A bow, crossbow or sling now shoots the ammunition that matches it: a sling no longer spends arrows when the arrows are listed first (#822). The match uses the ammunition's catalog id, which ammunition bought from the catalog now keeps. When no carried stock matches, the shot uses the first stock as before; ammunition already on a sheet, including starting ammunition, keeps the old rule. Saved characters get the weapon side at their next level-up or weapon purchase.
- The NPC character sheets and NPC inspect now offer the people the game says are at the party's place, as the party panel does, instead of the module's original list; after an NPC moves, they no longer offer it at the old place or refuse it at the new one. The original list is still used while the game cannot say who is present (#537).
- When another program holds a file the game needs, the waiting messages are now right (#826). On first launch the "Waiting for the browser files" line shows once and then every 10 seconds, instead of four times a second; and Save, Load and history recovery now say they are waiting for a file another program is using, instead of "waiting for a safe campaign boundary".
- In the web interface, when the active module cannot be read (or an interrupted journey finishes but the game cannot reload, or the party's location cannot be read after a resumed fight), the page now pauses with "Gameplay is paused. Choose Load, Reset, or Exit." instead of the session ending after that line, where typed input went nowhere and Start ran into the same error. The terminal already paused (#806).
- A fight the DM starts no longer fails to start when the terminal forces colored output (FORCE_COLOR) (#812): the game now reads the combat builder's typed result instead of its printed text. Running core/generators/combat_builder.py by hand now exits with code 1 when it does not save an encounter.
- Model-evaluation capture records for the effects classifier (T078) could name the wrong source file: its two callsites shared one registry entry, so after the legacy effects path ran in a session, later records from `core/ai/effects_agent.py` named `updates/update_character_effects.py`. Each record now names the file that made the call (#816).
- A character holding two of the same weapon (two daggers, or a javelin bought while carrying a stack of javelins) no longer gets two identical sets of attacks on the sheet: there is one per weapon and grip, described as in hand when either one is (#814). Saved characters are tidied at their next level-up or weapon purchase.
- A campaign reset's backup no longer includes leftover module-refresh rollback files from older builds (`modules/.commit_backups`, `modules/commit_state.json`) (#813). Before, copying such a backup back by hand could make the next start roll module files back to stale copies.
- After a level-up, a character's attacks built by the rules engine now show the new numbers (a higher to-hit as proficiency grows, a Monk's larger Martial Arts die), and a weapon bought in a shop gets its attacks at once. Before, only character creation wrote these attacks, so they kept their level-1 numbers and a bought weapon had none. Characters made before the thrown-weapon fix (#801) also get it this way, at their next level-up or weapon purchase. Attacks written by hand under other names are left as they are; one named after an owned weapon is replaced by the engine's at the first refresh, as at character creation; an engine-built attack that the DM model edited is rewritten with the engine's numbers at the next refresh.
- Two follow-ups to #448 for a game that has no party_tracker.json yet. The character-effects validator no longer looks up the active module it never used, so it can be built before the first save (this fixes tests/test_startup_review_provenance.py). In the web version, the storage panel shows empty storage before setup finishes, instead of "An internal error occurred".
- When the game starts and finishes a journey that was interrupted, but then cannot reload the game afterwards, it no longer closes without a word (#211). It says so in one line; the terminal pauses on the load / reset / quit menu and the web pauses on Load / Reset / Exit. If the cause is that the active module cannot be read, the #448 line names it instead.
- When another part of the game, or a second copy of the game open on the same game folder, holds a file the game is about to save, the save no longer waits silently (#803). It still waits and never gives up the save, but after a couple of seconds it says so: during a turn the status line shows "Waiting to save <file>: another part of the game is still saving it.", Save and Load show their own waiting line, and the log gets a warning every 10 seconds. If the game has already stopped because a save file is read-only, an ordinary file save waiting this way stops too.
- When a fight the DM starts cannot be set up, the DM is now told and answers again, instead of the game silently doing nothing (#444). If it fails again in the same turn, or a fight stops partway or is left at a combat prompt, you see one line; a fight left unfinished stays saved and resumes at the next start. A finished fight's record is now always that fight's own summary, never an earlier one. Resuming a fight no longer crashes when the party's location cannot be read: the fight's record is kept, and the game says so; the terminal pauses on the load / reset / quit menu and the web pauses on Load / Reset / Exit.
- In a fight, a character whose turn the game plays (a companion, or your own character while the game controls it) no longer spends one of its arrows when it throws a weapon (a javelin, or a dagger or handaxe thrown), and is no longer refused the throw when it has no arrows left (#801). Your own turns, which the DM rules, are unchanged. This applies to attacks the game builds from the engine at character creation; a hand-written attack can opt in with "thrown": true. Characters made before this update keep their old attacks until those are rebuilt.
- A headless start with a character file (`run_headless.py new-game --character FILE`) no longer refuses a character whose written armor class the starting engine projection would correct. Headless now checks the starting mechanics after the projection, as the interactive setup does; a sheet still wrong after it is refused, naming which check failed (#797).
- When another program on your computer (an antivirus scan, a sync client such as OneDrive, or a program that locks files) holds a game file the game is saving, the game no longer waits in silence: after two seconds it says which file it is waiting for and that closing that program lets it continue, and it still never gives up the save. If another save has already stopped the game because a file is read-only, a waiting save now stops too instead of waiting forever (#653).
- When the game cannot read which module the party is in (party_tracker.json missing, unreadable, or without a module), it no longer silently uses Keep_of_Doom, which could read another adventure's files and write game files into its folder (#448). It waits briefly if another process has the file locked; if the file still cannot be read, it shows one line naming the cause: the terminal pauses on the load / reset / quit menu, and the web pauses on Load / Reset / Exit.
- A new module's plot themes are no longer limited to 40 words (#347). Before, when the DM wrote a longer theme for a module the player had accepted, the module failed to build with a generic "failed validation" message. Themes still need at least 3 words and 1-3 comma-separated goals.
- When the DM model fails to pick where a module starts, the game no longer remembers its fallback (the first location of the first area) as the model's choice for every later visit (#308). The party still enters at the fallback that time, and the model is asked again on the next entry. A start the model names that does not exist in the module is no longer saved either, so it can no longer block every later entry; a start with the right location but the wrong area is corrected before it is saved.
- When the party finishes a new module whose areas have long ids (over 7 characters, which a module can get from a region with a long name), the DM now gets the usual prompt about what comes next (#310). Before, the game did not count that module at all, so it never showed as finished.
- Model-call capture records now name `main.py` as the source of the travel departure narration (T013) instead of `core/ai/action_handler.py` (#773). Older travel-narration code that could no longer run was removed with it; moves, their narration and saves are unchanged.
- A new module now keeps every alias the DM gave an NPC in its saved module file (#647). The game engine takes at most 16 per NPC; it still gets the first 16 usable ones, and the conversion report and the build log now say how many were left out, instead of the extras being cut silently.
- When the game cannot read a new module's files at startup because of a problem on your computer (a read error, a missing library), it no longer says the module's files did not pass the checks (#639). It now says the module's checks could not be finished and that it will be tried again at the next start. A module whose own files are broken is still reported as failing the checks.
- Creating a new adventure no longer shows the DM's narration of it before the module is built (#182). The DM could narrate the party's arrival somewhere that did not exist yet, and when the build failed that narration stayed on screen and in the story. Now a published module is narrated once it exists, and a failed build shows only its notice.
- Level-up no longer crashes, or drops skills, for a hero whose skills are stored as a list, as a new character's are: for example a Bard reaching level 2 and choosing Expertise (#769). Level-up now reads the proficient skills and Expertise from that list and adds a newly learned skill to it, instead of replacing it.
- Campaign `availableModules` no longer changes order from one start to the next (#761). The module refresh rebuilt the list from a set whenever it had a module to add, so the order followed Python's hash seed; it now keeps the listed order and appends new modules in sorted order, as startup reconciliation does.
- Leaving a module no longer takes it off campaign `availableModules` while it is still joined to the world (#747). Every crossing completes the module the party leaves, to write the visit summary, and that removed it until the next start, so the DM lost the "Other installed modules" line for the place the party had just left. Now only a module the world registry does not join is removed, and an unreadable registry removes nothing. `completedModules` still means visited and summarized.
- A start no longer keeps a module in campaign `availableModules` twice under two spellings, such as `The Thornwood Watch` next to `The_Thornwood_Watch` (#754). Each offered module is written once, by its registry id, and a joined module spelled with spaces is kept under its id instead of being dropped.
- Completing a module no longer adds module names that are not joined to the world to campaign `availableModules` (#746). The names come from the module summary (or the party tracker when that export fails) and are written by the model; now only a joined module is added, by its id ("The Thornwood Watch" counts as `The_Thornwood_Watch`). The summary still records the names as written.
- A module that is installed but not joined to the world, for example because its files did not pass the checks, is no longer offered to the DM or reachable by travel (#720). Campaign `availableModules` lists only joined modules and the party's own module, and each start removes other names an older save still lists. The DM's installed-module references leave such a module out. A move into it is refused before anything changes: the party stays where it is and the DM is told that place cannot be reached yet.
- Legacy character, item, quest, spell and save text now displays literally, including quoted names in NPC and saved-game buttons. Tooltips preserve descriptions without interpreting embedded HTML.
- A campaign reset no longer copies `modules/.integration_backups` into its safety backup. That folder, and any copy of it under `modules/backups/campaign_backup_*/modules/`, is left over from older builds, is never read by the game, and can be deleted by hand (#614).
- A native Windows start no longer freezes when `modules/world_registry.json` is read-only. The game shows one line saying the file is read-only and that a module cannot join until its Read-only setting is cleared and the game is started again; play continues meanwhile.
- A native Windows start no longer freezes when `modules/conversation_history/conversation_history.json` is read-only. The game shows one line naming the file and how to clear its Read-only setting, and does not start until it is cleared, because it cannot save the story while that file is read-only.
- A native Windows game no longer freezes when a save during play meets a read-only file. The game shows one line naming the file and how to clear its Read-only setting, and ends the session without saving anything more, so the next start, once the file is cleared, picks up from the last save.
- When a save during play meets a read-only file, the game now stops right there: it makes no further model calls, writes no further files, and no longer goes on with travel summaries, combat, a level-up or a Save first. A terminal combat or level-up ends at its next question instead of waiting for an answer it could not save.
- Leaving a location no longer ends the session when other module work, such as a module build, keeps the module-refresh lock busy for more than 5 seconds. The game shows "Waiting for module work to finish before recording your journey (N seconds)." and records the departure once that work finishes. The same applies when an interrupted journey is finished at the next start (#637).
- A start no longer skips a dropped-in module without a word when the game cannot safely read the state of its modules folder, for example after an interrupted module build. The game still leaves the module unjoined, and now shows one line naming it, saying it could not be checked this time and will be tried again at the next start. A start with no module waiting shows nothing (#638).
- A move the DM had already proposed and checked no longer calls the AI over and over when it keeps failing just before it happens, for example because the destination's records changed. The move is checked again at most twice; then the game shows "You remain where you are. That move could not be completed, so it hasn't happened. You can take another action here or Load a saved game." and nothing moves.
- Building a module no longer makes the game wait for the whole build. A Save, a Load or travel during a build used to wait until the build finished, and a second build could not start. Now a build holds the module lock only to reserve its name and to publish, so generation no longer blocks play. Publishing still holds the lock across up to three AI calls for a module built during play (one for a module built in the toolkit), so play can still wait briefly while a module is added. A build that has to wait for the lock now waits instead of failing, showing "Waiting for other game work to finish before continuing your module (N seconds)." Two builds of the same name get distinct names, and a crashed build keeps its name reserved, so the next build of that name gets a _v2 suffix.
- The first time an older game builds its roster record from the fights on record, one record that cannot be read (an odd encounter or roster entry, or a report that cannot be written) no longer brings back every monster the party already beat. That record is left out and listed in the conversion report, and every other fight on record is kept (#741).
- On a start or Load with a journal.json that cannot be read, the game now says once that companion memories could not be rebuilt from the journey chronicle this time, and play continues (#623). Before, the memory build was skipped silently.
- A one-time companion-memory upgrade that had stopped partway no longer resumes against a new journey chronicle after an unreadable journal.json was set aside, where it could overwrite an older companion memory (#653). The upgrade now skips the rest of that chronicle, logs a warning, and finishes with the campaign summaries.

## [0.2.0] - 2025-08-11

### Major UI and Media Update

This release brings significant improvements to the user interface, combat experience, and visual feedback systems.

#### Added
- **Combat Initiative Tracker**: Visual real-time combat tracker with animated portraits
  - Hover-activated video previews for monsters and NPCs
  - Dynamic HP display with color-coded health status
  - Automatic round tracking
  - Support for 30+ monster animations

- **Party Display System**: Persistent party member display outside combat
  - Real-time HP tracking for all party members
  - Character portraits with class-based defaults
  - NPC companion tracking

- **Time-of-Day System**: Dynamic environment visualization
  - Four time periods (sunrise, midday, sunset, nightfall)
  - Automatic image updates based on in-game time
  - Clean 60x60 adventure box display

- **Media Assets**: Comprehensive animation library
  - 30+ compressed monster video animations
  - NPC character animations
  - Thumbnail generation for all creatures
  - Class-based portrait defaults

- **Token Usage Tracking**: OpenAI API monitoring
  - Real-time tokens per minute (TPM) display
  - Requests per minute (RPM) tracking
  - Total token consumption monitoring

#### Changed
- **Skill System Refactor**: Improved skill handling with backward compatibility
  - Skills now stored as arrays for better AI interaction
  - Automatic proficiency bonus calculations
  - Support for both legacy and new formats

- **Combat Flow**: Fixed turn fragmentation issues
  - Improved prompt system for seamless multi-turn processing
  - Better handling of NPC and monster turns
  - Clearer player turn prompts

#### Fixed
- The Thornwood Watch: Bandit Captain Gorvek is now sized for the module's level 1 party. The module had no stat block for him, so the game generated the full-strength bandit captain (65 hit points, three attacks a turn), who could defeat a level 1 party in a round or two. The module now ships his stat block: 27 hit points, AC 15 with Parry, and two attacks a turn (scimitar and dagger). Campaigns that already generated Gorvek keep their copy; a new campaign uses the module's.
- Video reset issues during 5-second refresh cycles
- Vertical scrollbar problems in initiative tracker
- Portrait upload and positioning system
- Combat conversation compression for character formatting
- Saving throws layout optimization

#### Technical
- Added comprehensive video compression utility
- Improved .gitignore for proper media tracking
- GPT-5 model integration with reasoning effort levels
- Enhanced file organization and import patterns

## [0.1.0] - 2025-01-20

### Initial Alpha Release

This is the first public alpha release of NeverEndingQuest, an AI-powered Dungeon Master for tabletop roleplaying using the world's most popular 5th edition system.

#### Features
- **Core Gameplay**
  - Complete 5th edition rules implementation with automated combat
  - Character creation wizard with class, race, and background selection
  - Persistent character progression with XP and leveling
  - Inventory management and equipment tracking
  - Spell slot tracking and magical effects
  - SRD 5.2.1 compliant content under CC BY 4.0

- **AI Dungeon Master**
  - Natural language processing for player actions
  - Dynamic narration and scene descriptions
  - NPC dialogue and personality management
  - Quest and plot progression tracking
  - Intelligent combat encounter management
  - Validation system to ensure consistent gameplay

- **Module System**
  - Two starter modules included:
    - The Thornwood Watch (Level 1-3): Stop a sorcerer corrupting the wilderness
    - Keep of Doom (Level 3-5): Lift the curse from an ancient keep
  - Hub-and-spoke architecture for infinite adventures
  - Module transition with context preservation
  - Dynamic area and location management
  - AI can create new modules when adventures complete

- **Innovation: Context Management**
  - Conversation compression to overcome AI memory limits
  - Persistent world state across sessions
  - NPC memory and relationship tracking
  - Adventure chronicle generation

- **Web Interface**
  - Real-time character sheet display
  - Interactive command interface
  - Combat tracker with initiative order
  - Visual dice rolling
  - Auto-scrolling adventure log
  - Tabbed character data viewer

#### Known Limitations
- Alpha release - expect bugs and rough edges
- Limited to two modules currently (AI can generate more)
- Requires OpenAI API key (Claude support coming)
- Web interface required for optimal experience
- Some combat edge cases may need refinement

#### Requirements
- Python 3.8+
- OpenAI API key with GPT-4 access
- Modern web browser
- ~100MB disk space

#### Legal
- Uses content from SRD 5.2.1 under Creative Commons Attribution 4.0
- Fair Source License for codebase
- No affiliation with Wizards of the Coast

## [Unreleased] - 2025-01-20

### Changed
- **Major Codebase Reorganization** for better maintainability:
  - All Python modules organized into logical directories:
    - `core/` - Core game engine (ai, generators, managers, validation)
    - `utils/` - Utility functions and helpers
    - `updates/` - State update modules
    - `web/` - Web interface
  - Module builder moved to `core/generators/module_builder.py`
  - Conversation history files moved to `modules/conversation_history/`
  - Updated all import paths throughout the codebase (100% import success)
  - Fixed 47+ import issues across 22 files
  - Added comprehensive import testing tools

### Added
- AI Autonomous Module Creation system:
  - AI DM can create new modules when current adventures are complete
  - Narrative-driven module generation from rich text descriptions
  - AI parsing of embedded parameters (areas, locations, level ranges)
  - Fully agentic system - AI controls all aspects of module creation
  - Conditional prompt injection only when module completion detected
- New `createNewModule` action for AI DM
- Enhanced `module_builder.py` with `ai_driven_module_creation` function
- AI narrative parser for extracting module parameters from prose
- Module creation prompt that guides contextual adventure generation
- Interactive tabs in the web interface for viewing player data:
  - Inventory tab showing equipment, weapons, and currency
  - Character Stats tab displaying basic info, combat stats, and abilities
  - NPCs tab listing party NPCs with their current status
- Auto-refresh of tab data every 5 seconds
- Socket.IO handlers for fetching character data from JSON files
- Responsive styling for tabbed interface with dark theme

### Fixed
- Web interface output routing to properly separate game narration and debug information
- Only "Dungeon Master:" messages appear in the game output panel
- All other output (DEBUG, ERROR, system messages, etc.) now goes to the debug panel
- Fixed issue where DM dialogue containing quotes or colons was incorrectly split between panels
- Improved detection of player status lines vs. DM content to prevent incorrect panel routing

## [0.1.0] - 2025-01-17

### Added
- New `generate_prerolls.py` module that pre-generates dice rolls for all combat actions, preventing the LLM from deciding roll outcomes
- Explicit character type labeling in combat (PLAYER, NPC, ENEMY) for clearer differentiation
- Import for `generate_prerolls` function in `combat_manager.py`
- Preroll text generation before each combat round with:
  - Attack rolls
  - Damage rolls (using proper damage dice from creature stats)
  - Saving throw rolls
  - Ability check rolls
  - Clear labeling of creature types and relationships
- Web-based interface for the game with Flask and SocketIO:
  - Separate panels for game output and debug information
  - Real-time updates using WebSockets
  - Automatic browser launch when starting the game
  - Professional dark theme UI
  - Input handling through web interface
- `web_interface.py` - Flask server with SocketIO for real-time communication
- `templates/game_interface.html` - Modern web UI with split panel design
- `run_web.py` - Simple launcher script that starts the web interface

### Changed
- Combat AI no longer determines dice roll outcomes - all rolls are pre-generated
- Enhanced creature type identification with explicit labels:
  - PLAYER CHARACTER: Controlled by the human player
  - NPC: Friendly non-player character allied with the player
  - ENEMY: Hostile monster fighting against the player
- Updated combat prompts to include pre-generated rolls for each round
- Updated `requirements.txt` to include Flask and SocketIO dependencies

### Improved
- Fairness of combat by removing AI bias in dice rolling
- Transparency of combat mechanics with explicit pre-rolled values
- Clarity of character roles and allegiances in combat encounters
- User experience with a modern web interface instead of terminal-only output

### Fixed
- Previously fixed XP calculation path issue for monster files
- Previously fixed .gitignore to exclude runtime and debug files